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
import calendar
import json
import os
import pathlib
import subprocess
import sys
import time
from urllib.parse import quote

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "chain"))
import github
import kit  # noqa: E402

REPO = kit.REPO
FIELDS = "state,isDraft,author,headRefOid,baseRefOid,baseRefName,mergeStateStatus,reviewDecision,statusCheckRollup,mergedBy,mergeCommit"
LOG = kit.work("landings.jsonl")
APPROVE_ONLY = "--approve-only" in sys.argv[6:]
# GitHub treats skipped and neutral checks as non-failures for required status checks.
PASSING = ("SUCCESS", "SKIPPED", "NEUTRAL")
RED_RESULTS = ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED")
number, head, approver, reviewed, reviewer = sys.argv[1:6]
if reviewed != head:
    sys.exit(f"STOP: reviewed {reviewed[:8]} is not the head {head[:8]}; the review must pin the exact head")


def gh(user, *args, check=True):
    try:
        proc = github.run(list(args), env=kit.gh_env(user), check=True)
    except github.Limited as lim:  # GitHub paused this account: the chain reads RESULT and retries after `until`
        print(f"RESULT: {lim.result()}")
        sys.exit(github.EX_LIMITED)
    except github.GitHubError as err:
        if check:
            sys.exit(f"STOP: gh {' '.join(args[:2])} failed: {str(err)[:300]}")
        return subprocess.CompletedProcess(args, 1, "", str(err))  # check=False callers read returncode and stderr
    return proc.stdout if check else proc


def state():
    return json.loads(gh(approver, "pr", "view", number, "-R", REPO, "--json", FIELDS))


def results(s):
    return kit.check_results(s["statusCheckRollup"])


def required_checks(s):
    """Required status contexts from rulesets and classic protection for this PR's base."""
    branch = quote(s["baseRefName"], safe="")
    endpoint = f"repos/{REPO}/rules/branches/{branch}"
    response = gh(approver, "api", endpoint, check=False)
    if response.returncode:
        plan_message = "Upgrade to GitHub Pro or make this repository public to enable this feature."
        if "HTTP 403" not in response.stderr or plan_message not in response.stderr:
            sys.exit(f"STOP: gh api {endpoint} failed: {response.stderr[:300]}")
        rules = []
    else:
        rules = json.loads(response.stdout)
    if not isinstance(rules, list):
        sys.exit(f"STOP: required checks for base {s['baseRefName']} returned an invalid rules response")
    required = {
        check.get("context") or check.get("name")
        for rule in rules if rule.get("type") == "required_status_checks"
        for check in (rule.get("parameters") or {}).get("required_status_checks", [])
        if isinstance(check, dict) and (check.get("context") or check.get("name"))
    }
    protection = gh(approver, "api", f"repos/{REPO}/branches/{branch}/protection/required_status_checks", check=False)
    if protection.returncode and "HTTP 404" not in protection.stderr:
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
    return required


def not_passing(s, required):
    found = results(s)
    return {name: found.get(name) for name in required if found.get(name) not in PASSING}


def report_optional_red(s, required, reported):
    found = results(s)
    red = {name: result for name, result in found.items()
           if name not in required and result in RED_RESULTS and name not in reported}
    if red:
        print(f"non-required checks red (not blocking): {red}")
        reported.update(red)


def latest_dod():
    """The newest dod/ready-for-review run on the head: (completed epoch or None, conclusion, summary)."""
    runs = json.loads(gh(approver, "api", f"repos/{REPO}/commits/{head}/check-runs?check_name=dod/ready-for-review"))
    runs = sorted(runs.get("check_runs", []), key=lambda r: r.get("started_at") or "")
    if not runs:
        return None, None, ""
    run = runs[-1]
    done = run.get("completed_at")
    stamp = calendar.timegm(time.strptime(done, "%Y-%m-%dT%H:%M:%SZ")) if done else None
    return stamp, run.get("conclusion"), ((run.get("output") or {}).get("summary") or "")[:400]


s = state()
if s["state"] != "OPEN" or s["headRefOid"] != head:
    sys.exit(f"STOP: #{number} is {s['state']} at {s['headRefOid']}, expected OPEN at {head}")
if s["author"]["login"] == approver:
    sys.exit(f"STOP: {approver} wrote #{number} and cannot approve it")
required = required_checks(s)
missing = not_passing(s, required)
if missing:
    sys.exit(f"STOP: required checks not green on {head[:8]}: {missing}")
reported_optional = {}
report_optional_red(s, required, reported_optional)
ci_runs = {c.get("name") or c.get("context"): c.get("detailsUrl") or c.get("targetUrl")
           for c in s["statusCheckRollup"] if (c.get("name") or c.get("context")) in required}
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
if not approved and APPROVE_ONLY:  # pinned to the reviewed commit: a push in these seconds is not approved
    gh(approver, "api", "-X", "POST", f"repos/{REPO}/pulls/{number}/reviews", "-f", f"commit_id={head}",
       "-f", "event=APPROVE", "-f", f"body=Reviewed at {head}")
elif not approved:
    gh(approver, "pr", "review", number, "-R", REPO, "--approve", "--body", f"Reviewed at {head}")
print("already approved by" if approved else "approved as", approver)
if APPROVE_ONLY and (now := state()["headRefOid"]) != head:  # the caller must not record this PR as approved at `head`
    sys.exit(f"STOP: head moved to {now}")
if s["isDraft"]:  # approve-only too: a live batch landed PRs that were ready and approved
    gh(kit.MERGER, "pr", "ready", number, "-R", REPO)
    print("marked ready")
def record(**row):
    with open(LOG, "a") as fh:
        fh.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "pr": number, "head": head,
                             "reviewed": reviewed, "reviewer": reviewer, "approver": approver, "ci": ci_runs, **row}) + "\n")


if APPROVE_ONLY:
    record(base=s.get("baseRefOid"), state=s["state"], approve_only=True,
           optional_red_checks=reported_optional)
    sys.exit(0)
time.sleep(int(os.environ.get("LAND_PAUSE", "0")))  # gives the dry-run bot time to log its decision
ready_at = time.time()

end = time.time() + 300
while True:
    s = state()
    if s["headRefOid"] != head:
        sys.exit(f"STOP: head moved to {s['headRefOid']}")
    if s["state"] == "MERGED":  # the bot merged it during this wait: landed (GitHub reports UNKNOWN, not CLEAN)
        break
    required = required_checks(s)
    report_optional_red(s, required, reported_optional)
    pending = not_passing(s, required)
    red = {k: v for k, v in pending.items() if v in RED_RESULTS}
    if red:
        if s["mergeStateStatus"] == "UNSTABLE" and set(red) == {"dod/ready-for-review"}:
            # The gate re-runs when the PR turns ready; a red result from before then is stale.
            done, conclusion, summary = latest_dod()
            if done is not None and done >= ready_at - 5 and conclusion == "failure":
                sys.exit(f"STOP: dod/ready-for-review failed after ready: {summary}")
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
    if s["mergeStateStatus"] in ("BEHIND", "DIRTY") or time.time() > end:
        waiting = pending
        sys.exit(f"STOP: {s['mergeStateStatus']} {s['reviewDecision']}; not green: {waiting}")
    time.sleep(15)

# The merge bot merges an approved, ready, CLEAN PR on its own; merging here too races it
# ("Merge already in progress"). Wait for the bot, and merge directly only if it has not acted.
end = time.time() + 240
while time.time() < end:
    s = state()
    if s["state"] == "MERGED" or s["headRefOid"] != head:
        break
    time.sleep(15)
if s["state"] == "OPEN" and s["headRefOid"] == head:
    print("the merge bot did not merge within 4 min; merging directly")
    gh(kit.MERGER, "pr", "merge", number, "-R", REPO, "--merge", "--match-head-commit", head)
    time.sleep(3)
s = state()
merge = (s.get("mergeCommit") or {}).get("oid")
print(f"#{number} {s['state']} by {(s.get('mergedBy') or {}).get('login')} merge commit {merge}")
record(base=s.get("baseRefOid"), state=s["state"], merge_commit=merge,
       optional_red_checks=reported_optional)
