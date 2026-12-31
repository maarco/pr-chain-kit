#!/usr/bin/env python3
"""Approve, ready and merge one PR at an exact head. Stops on anything unexpected. Prints no tokens.

Usage: land_pr.py <number> <full head sha> <approver account> <reviewed sha> <reviewer and verdict source> [--approve-only] [--batch]
--approve-only (batch landing): the same checks without the BEHIND/DIRTY stop, then the status and an approval tied to
the exact head (STOP "head moved" when it moved meanwhile); marks a draft ready, then exits 0; never merges.
--batch (the batch PR itself): retained for invocation compatibility; skipped and neutral required checks pass in every mode.
In every mode there is no second approval when the approver already approved this head.
WRITES to GitHub: a review/independent commit status (as the approver, or as KIT_MERGER when the approver cannot write
statuses), an approval (as the approver), ready-for-review and the merge (as KIT_MERGER); appends to $KIT_WORK/landings.jsonl.
Refuses unless the reviewed sha IS the head. Appends PR, head, base, reviewer, the CI run links of the required
checks on that exact head, and the merge commit to landings.jsonl (private audit evidence).
Reads: KIT_REPO, KIT_MERGER, KIT_WORK; env LAND_PAUSE (seconds to pause after ready, default 0).
"""
import json
import os
import pathlib
import re
import subprocess
import sys
import time
from datetime import datetime
from urllib.parse import quote

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "chain"))
import github
import kit  # noqa: E402

REPO = kit.REPO
FIELDS = "state,isDraft,author,headRefOid,baseRefOid,baseRefName,mergeStateStatus,reviewDecision,statusCheckRollup,mergedBy,mergeCommit"
LOG = kit.work("landings.jsonl")
APPROVE_ONLY = "--approve-only" in sys.argv[6:]
PASSING = kit.PASSING_RESULTS
RED_RESULTS = kit.RED_RESULTS
PLAN_UNAVAILABLE = "gh: Upgrade to GitHub Pro or make this repository public to enable this feature. (HTTP 403)"
number, head, approver, reviewed, reviewer = sys.argv[1:6]
if reviewed != head:
    sys.exit(f"STOP: reviewed {reviewed[:8]} is not the head {head[:8]}; the review must pin the exact head")


shared_publisher = None
expected_base = None
if os.environ.get("PR_CHAIN_LANDING_OWNERS") or os.environ.get("PR_CHAIN_CONFIG"):
    import config
    import shared_landing

    config.configure_standalone()
    expected_base = config.CFG.branch
    shared_publisher = shared_landing.publisher_from_context(config, os.environ.get(shared_landing.CONTEXT, "{}"),
                                                            REPO, int(number), head)


def gh(user, *args, check=True):
    try:
        env = kit.gh_env(user)
        mutating = args[:2] in (("pr", "ready"), ("pr", "merge")) or args[:3] == ("api", "-X", "POST")
        if shared_publisher is not None and mutating:
            current = state()
            if current["headRefOid"] != head or current["state"] != "OPEN":
                sys.exit(f"STOP: #{number} is {current['state']} at {current['headRefOid']}, expected OPEN at {head}")
            proc = shared_landing.run(shared_publisher, REPO, int(number), head, user, args, env, base=expected_base)
        else:
            proc = github.run(list(args), env=env, check=check)
            if (not check and proc.returncode == github.EX_LIMITED
                    and proc.stderr.startswith("GitHub rate limit: paused until ")):
                # check=False preserves the raw gh response for policy reads. Consult only the local guard so a rate
                # limit still follows RESULT/LIMITED without starting gh a second time.
                resource = github.resource_of(args) or "core"
                github.guard_for(env).check(resource)
                raise github.Limited(resource, time.time() + github.MIN_BLOCK)
    except github.Limited as lim:  # GitHub paused this account: the chain reads RESULT and retries after `until`
        print(f"RESULT: {lim.result()}")
        sys.exit(github.EX_LIMITED)
    except github.GitHubError as err:
        if check:
            sys.exit(f"STOP: gh {' '.join(args[:2])} failed: {str(err)[:300]}")
        return subprocess.CompletedProcess(args, 1, "", str(err))  # check=False callers read returncode and stderr
    return proc.stdout if check else proc


def state():
    row = json.loads(gh(approver, "pr", "view", number, "-R", REPO, "--json", FIELDS))
    if expected_base is not None and row.get("baseRefName") != expected_base:
        sys.exit(f"STOP: #{number} targets {row.get('baseRefName')}, expected {expected_base}")
    return row


def results(s):
    return kit.check_results(s["statusCheckRollup"])


def required_checks(s):
    """Required status contexts from rulesets and classic protection for this PR's base."""
    branch = quote(s["baseRefName"], safe="")
    endpoint = f"repos/{REPO}/rules/branches/{branch}"
    response = gh(approver, "api", endpoint, check=False)
    rules_plan_unavailable = False
    if response.returncode:
        rules_plan_unavailable = response.stderr.strip() == PLAN_UNAVAILABLE
        if not rules_plan_unavailable:
            sys.exit(f"STOP: gh api {endpoint} failed: {response.stderr[:300]}")
        rules = []
    else:
        rules = json.loads(response.stdout)
    if not isinstance(rules, list):
        sys.exit(f"STOP: required checks for base {s['baseRefName']} returned an invalid rules response")
    required = set()
    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(rule.get("type"), str) or not rule["type"]:
            sys.exit(f"STOP: required checks for base {s['baseRefName']} returned an invalid rules response")
        if rule["type"] != "required_status_checks":
            continue
        parameters = rule.get("parameters")
        if not isinstance(parameters, dict) or not isinstance(parameters.get("required_status_checks"), list):
            sys.exit(f"STOP: required checks for base {s['baseRefName']} returned an invalid rules response")
        for check in parameters["required_status_checks"]:
            context = check.get("context") or check.get("name") if isinstance(check, dict) else None
            if not isinstance(check, dict) or not isinstance(context, str) or not context:
                sys.exit(f"STOP: required checks for base {s['baseRefName']} returned an invalid rules response")
            required.add(context)
    protection = gh(approver, "api", f"repos/{REPO}/branches/{branch}/protection/required_status_checks", check=False)
    classic_plan_unavailable = False
    if protection.returncode:
        classic_plan_unavailable = protection.stderr.strip() == PLAN_UNAVAILABLE
        if not classic_plan_unavailable and "HTTP 404" not in protection.stderr:
            sys.exit(f"STOP: classic required checks for base {s['baseRefName']} failed: {protection.stderr[:300]}")
    classic = json.loads(protection.stdout) if protection.returncode == 0 else {}
    if not isinstance(classic, dict):
        sys.exit(f"STOP: classic required checks for base {s['baseRefName']} returned an invalid response")
    contexts = classic.get("contexts", [])
    checks = classic.get("checks", [])
    if (not isinstance(contexts, list) or any(not isinstance(context, str) or not context for context in contexts)
            or not isinstance(checks, list) or any(not isinstance(check, dict) for check in checks)):
        sys.exit(f"STOP: classic required checks for base {s['baseRefName']} returned an invalid response")
    required.update(contexts)
    for check in checks:
        context = check.get("context") or check.get("name")
        if not isinstance(context, str) or not context:
            sys.exit(f"STOP: classic required checks for base {s['baseRefName']} returned an invalid response")
        required.add(context)
    if rules_plan_unavailable and classic_plan_unavailable:
        # This installation has no server-side gate to report. Keep the chain's configured checks blocking
        # on the exact PR head instead of silently treating two unavailable policy sources as no requirements.
        required.update(kit.CHECKS)
        if not required:
            sys.exit(f"STOP: GitHub required-check policy for base {s['baseRefName']} is unavailable and no checks are configured")
    return required


def not_passing(s, required):
    found = results(s)
    return {name: found.get(name) for name in required if found.get(name) not in PASSING}


def require_green(s, defer_dod=False):
    required = required_checks(s)
    if s["isDraft"] or defer_dod:
        # GitHub reruns this check on the ready PR; the stale draft result is not merge evidence.
        required.discard("dod/ready-for-review")
    missing = not_passing(s, required)
    if missing:
        sys.exit(f"STOP: required checks not green on {head[:8]}: {missing}")
    return required


def check_urls(s, required):
    latest = kit.latest_checks(s["statusCheckRollup"])
    return {name: latest[name].get("detailsUrl") or latest[name].get("targetUrl") for name in required}


def report_optional_red(s, required, reported):
    found = results(s)
    red = {name: result for name, result in found.items()
           if name not in required and result in RED_RESULTS and name not in reported}
    if red:
        print(f"non-required checks red (not blocking): {red}")
        reported.update(red)


def latest_dod():
    """The newest dod/ready-for-review run on the head: (identity, conclusion, summary)."""
    runs = json.loads(gh(approver, "api", f"repos/{REPO}/commits/{head}/check-runs?check_name=dod/ready-for-review"))
    runs = sorted(
        runs.get("check_runs", []), key=lambda r: (r.get("started_at") or "", int(r.get("id") or 0))
    )
    if not runs:
        return None, None, ""
    run = runs[-1]
    identity = (run.get("id"), run.get("started_at"))
    return identity, run.get("conclusion"), ((run.get("output") or {}).get("summary") or "")[:400]


def latest_ready_event():
    rows = gh(
        approver, "api", f"repos/{REPO}/issues/{number}/timeline?per_page=100", "--paginate", "--jq",
        '.[] | select(.event == "ready_for_review") | "\\(.id) \\(.created_at)"',
    ).splitlines()
    events = [row.split(maxsplit=1) for row in rows]
    if not events:
        return None, None
    return max(events, key=lambda event: (datetime.fromisoformat(event[1]), int(event[0])))


def started_after_ready(identity, ready_at):
    started_at = identity[1] if identity else None
    if not started_at or not ready_at:
        return False
    started = datetime.fromisoformat(started_at)
    ready = datetime.fromisoformat(ready_at)
    return started > ready


def started_at_ready(identity, ready_at):
    started_at = identity[1] if identity else None
    if not started_at or not ready_at:
        return False
    return datetime.fromisoformat(started_at) == datetime.fromisoformat(ready_at)


s = state()
expected_base = s["baseRefName"]
if s["state"] != "OPEN" or s["headRefOid"] != head:
    sys.exit(f"STOP: #{number} is {s['state']} at {s['headRefOid']}, expected OPEN at {head}")
if s["author"]["login"] == approver:
    sys.exit(f"STOP: {approver} wrote #{number} and cannot approve it")
required = require_green(s)
reported_optional = {}
report_optional_red(s, required, reported_optional)
ci_runs = check_urls(s, required)
print(f"#{number} required checks green on {head[:8]}:", "; ".join(f"{k} {v}" for k, v in sorted(ci_runs.items())))
if s["mergeStateStatus"] in ("BEHIND", "DIRTY") and not APPROVE_ONLY:
    sys.exit(f"STOP: #{number} is {s['mergeStateStatus']}")

status_args = ("api", "-X", "POST", f"repos/{REPO}/statuses/{head}", "-f", "state=success",
               "-f", "context=review/independent", "-f", "description=Independent review passed at this head")
status_poster = approver
status = gh(approver, *status_args, check=False)
if status.returncode:
    if ("HTTP 404" in status.stderr or "HTTP 403" in status.stderr) and kit.MERGER and kit.MERGER != approver:
        gh(kit.MERGER, *status_args)
        status_poster = kit.MERGER
    else:
        sys.exit(f"STOP: gh api -X failed: {status.stderr[:300]}")
print(f"review/independent posted as {status_poster}")
approved = f"{approver} {head}" in gh(  # one approval per account and commit, however often a land is retried
    approver, "api", "--paginate", f"repos/{REPO}/pulls/{number}/reviews",
    "--jq", '.[] | select(.state == "APPROVED") | "\\(.user.login) \\(.commit_id)"').splitlines()
if not approved and (APPROVE_ONLY or shared_publisher is not None):  # pinned to the reviewed commit: a push in these seconds is not approved
    gh(approver, "api", "-X", "POST", f"repos/{REPO}/pulls/{number}/reviews", "-f", f"commit_id={head}",
       "-f", "event=APPROVE", "-f", f"body=Reviewed at {head}")
elif not approved:
    gh(approver, "pr", "review", number, "-R", REPO, "--approve", "--body", f"Reviewed at {head}")
print("already approved by" if approved else "approved as", approver)
if APPROVE_ONLY and (now := state()["headRefOid"]) != head:  # the caller must not record this PR as approved at `head`
    sys.exit(f"STOP: head moved to {now}")
was_draft = s["isDraft"]
pre_ready_dod = pre_ready_dod_conclusion = None
pre_ready_event_id = ready_at = None
if was_draft:
    pre_ready_dod, pre_ready_dod_conclusion, _ = latest_dod()
    pre_ready_event_id, _ = latest_ready_event()
if was_draft:  # approve-only too: a live batch landed PRs that were ready and approved
    gh(kit.MERGER, "pr", "ready", number, "-R", REPO)
    ready_event_id, ready_at = latest_ready_event()
    if ready_event_id == pre_ready_event_id:
        ready_at = None
    print("marked ready")
def record(**row):
    with open(LOG, "a") as fh:
        fh.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "pr": number, "head": head,
                             "reviewed": reviewed, "reviewer": reviewer, "approver": approver, "ci": ci_runs, **row}) + "\n")


if APPROVE_ONLY:
    s = state()
    if s["state"] != "OPEN" or s["headRefOid"] != head:
        sys.exit(f"STOP: #{number} is {s['state']} at {s['headRefOid']}, expected OPEN at {head}")
    ci_runs = check_urls(s, require_green(s, defer_dod=was_draft))
    if was_draft:
        end = time.time() + 300
        tied_failure_identity = None
        while True:
            if not ready_at:
                ready_event_id, event_at = latest_ready_event()
                if ready_event_id != pre_ready_event_id:
                    ready_at = event_at
            s = state()
            if s["state"] != "OPEN" or s["headRefOid"] != head:
                sys.exit(f"STOP: #{number} is {s['state']} at {s['headRefOid']}, expected OPEN at {head}")
            identity, conclusion, summary = latest_dod()
            fresh = started_after_ready(identity, ready_at)
            if conclusion and conclusion.upper() in PASSING:
                break
            if fresh and conclusion and conclusion.upper() not in PASSING:
                sys.exit(f"STOP: dod/ready-for-review failed after ready: {summary}")
            tied_failure = (started_at_ready(identity, ready_at) and identity != pre_ready_dod
                            and conclusion and conclusion.upper() not in PASSING)
            if tied_failure and identity == tied_failure_identity:
                sys.exit(f"STOP: dod/ready-for-review failed after ready: {summary}")
            tied_failure_identity = identity if tied_failure else None
            old_red = not fresh and (
                conclusion and conclusion.upper() not in PASSING
                or pre_ready_dod_conclusion and pre_ready_dod_conclusion.upper() not in PASSING
            )
            if not fresh and not old_red:
                break
            if time.time() > end:
                if not fresh:
                    sys.exit(f"STOP: dod/ready-for-review still red and not re-run since ready: {summary}")
                sys.exit(f"STOP: dod/ready-for-review still pending after ready: {summary}")
            time.sleep(15)
    record(base=s.get("baseRefOid"), state=s["state"], approve_only=True,
           optional_red_checks=reported_optional)
    sys.exit(0)
time.sleep(int(os.environ.get("LAND_PAUSE", "0")))  # gives the dry-run bot time to log its decision

end = time.time() + 300
tied_failure_identity = None
while True:
    s = state()
    if s["headRefOid"] != head:
        sys.exit(f"STOP: head moved to {s['headRefOid']}")
    if s["state"] == "MERGED":  # the bot merged it during this wait: landed (GitHub reports UNKNOWN, not CLEAN)
        break
    if s["mergeStateStatus"] in ("BEHIND", "DIRTY"):
        sys.exit(f"STOP: #{number} is {s['mergeStateStatus']}")
    if was_draft:
        if not ready_at:
            ready_event_id, event_at = latest_ready_event()
            if ready_event_id != pre_ready_event_id:
                ready_at = event_at
        identity, conclusion, summary = latest_dod()
        fresh = started_after_ready(identity, ready_at)
        ready_conclusion = conclusion if identity != pre_ready_dod else pre_ready_dod_conclusion
        if fresh and conclusion and conclusion.upper() not in PASSING:
            sys.exit(f"STOP: dod/ready-for-review failed after ready: {summary}")
        tied_failure = (started_at_ready(identity, ready_at) and identity != pre_ready_dod
                        and conclusion and conclusion.upper() not in PASSING)
        if tied_failure and identity == tied_failure_identity:
            sys.exit(f"STOP: dod/ready-for-review failed after ready: {summary}")
        tied_failure_identity = identity if tied_failure else None
        if not ready_conclusion or ready_conclusion.upper() not in PASSING:
            if time.time() > end:
                if not fresh:
                    sys.exit(f"STOP: dod/ready-for-review still red and not re-run since ready: {summary}")
                sys.exit(f"STOP: dod/ready-for-review still pending after ready: {summary}")
            time.sleep(15)
            continue
    required = required_checks(s)
    report_optional_red(s, required, reported_optional)
    pending = not_passing(s, required)
    red = {k: v for k, v in pending.items() if v in RED_RESULTS}
    if red:
        if s["mergeStateStatus"] == "UNSTABLE" and set(red) == {"dod/ready-for-review"}:
            # The gate re-runs when the PR turns ready; a red result from before then is stale.
            _, _, summary = latest_dod()
            if time.time() > end:
                sys.exit(f"STOP: dod/ready-for-review still red and not re-run since ready: {summary}")
            time.sleep(15)
            continue
        sys.exit(f"STOP: required checks not green on {head[:8]}: {red}")
    if s["mergeStateStatus"] == "CLEAN":
        if pending:
            sys.exit(f"STOP: required checks not green on {head[:8]}: {pending}")
        break
    if not pending and s["mergeStateStatus"] == "UNSTABLE":
        # GitHub can report UNSTABLE for optional checks; only active required checks gate this land.
        break
    if s["mergeStateStatus"] == "UNSTABLE" and not red:
        # Required checks can be pending without a red conclusion; wait for them to settle.
        if time.time() > end:
            waiting = sorted(pending)
            sys.exit(f"STOP: UNSTABLE with required checks still pending: {waiting}")
        time.sleep(15)
        continue
    if time.time() > end:
        waiting = pending
        sys.exit(f"STOP: {s['mergeStateStatus']} {s['reviewDecision']}; not green: {waiting}")
    time.sleep(15)


def settled(s):
    """GitHub counts an approval, works out the merge state and reruns the readiness check some seconds late (#935)."""
    global ready_at
    if was_draft:
        if not ready_at:
            ready_event_id, event_at = latest_ready_event()
            if ready_event_id != pre_ready_event_id:
                ready_at = event_at
        identity, conclusion, _ = latest_dod()
        if not started_after_ready(identity, ready_at) or not conclusion:
            return False
    return (not s["isDraft"] and s.get("reviewDecision") != "REVIEW_REQUIRED"
            and s["mergeStateStatus"] not in ("UNKNOWN", "BLOCKED"))


# A merge bot merges an approved, ready, CLEAN PR on its own; merging here too races it ("Merge already in progress").
# Where the settings name one, it gets its turn first. Without one, the first settled reading decides.
start = time.time()
while True:
    s = state()
    waited = time.time() - start
    if (s["state"] != "OPEN" or s["headRefOid"] != head or waited >= max(240, kit.MERGE_BOT_WAIT)
            or waited >= kit.MERGE_BOT_WAIT and settled(s)):
        break
    bot_wait_remaining = kit.MERGE_BOT_WAIT - waited
    time.sleep(min(15, bot_wait_remaining) if bot_wait_remaining > 0 else 15)
if s["state"] == "OPEN" and s["headRefOid"] == head and s["mergeStateStatus"] == "UNKNOWN":
    unknown_end = time.time() + 120
    while time.time() < unknown_end:
        time.sleep(5)
        s = state()
        if s["state"] != "OPEN" or s["headRefOid"] != head or s["mergeStateStatus"] != "UNKNOWN":
            break
if s["state"] == "OPEN" and s["headRefOid"] == head:
    review_blocked = s.get("reviewDecision") in ("CHANGES_REQUESTED", "REVIEW_REQUIRED")
    if s["mergeStateStatus"] in ("BEHIND", "DIRTY") and not s.get("isDraft") and not review_blocked:
        sys.exit(f"STOP: #{number} is {s['mergeStateStatus']}")  # the base moved while the merge bot was given its turn
    if s.get("isDraft") or s["mergeStateStatus"] not in ("CLEAN", "UNSTABLE") or review_blocked:
        sys.exit(f"STOP: #{number} is no longer ready to merge ({s['mergeStateStatus']}, {s.get('reviewDecision')})")
    ci_runs = check_urls(s, require_green(s))
    if was_draft:
        identity, conclusion, summary = latest_dod()
        ready_conclusion = conclusion if identity != pre_ready_dod else pre_ready_dod_conclusion
        fresh = started_after_ready(identity, ready_at)
        tied_failure = (started_at_ready(identity, ready_at) and identity != pre_ready_dod
                        and conclusion and conclusion.upper() not in PASSING)
        if (fresh or tied_failure) and conclusion and conclusion.upper() not in PASSING:
            sys.exit(f"STOP: dod/ready-for-review failed after ready: {summary}")
        if not ready_conclusion or ready_conclusion.upper() not in PASSING:
            if not fresh:
                sys.exit(f"STOP: dod/ready-for-review still red and not re-run since ready: {summary}")
            sys.exit(f"STOP: dod/ready-for-review did not pass after ready: {summary}")
    if kit.MERGE_BOT_WAIT:
        print(f"the merge bot did not merge within {kit.MERGE_BOT_WAIT / 60:g} min; merging directly")
    gh(kit.MERGER, "pr", "merge", number, "-R", REPO, "--merge", "--match-head-commit", head)
    time.sleep(3)
s = state()
merge = (s.get("mergeCommit") or {}).get("oid")
if (s["state"] != "MERGED" or s["headRefOid"] != head
        or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", merge or "")):
    sys.exit(f"STOP: GitHub has not confirmed a merge of #{number} at {head} into {expected_base}")
print(f"#{number} {s['state']} by {(s.get('mergedBy') or {}).get('login')} merge commit {merge}")
record(base=s.get("baseRefOid"), state=s["state"], merge_commit=merge,
       optional_red_checks=reported_optional)
