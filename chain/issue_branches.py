"""Classify issue-named remote branches shared by the picker and board."""

import re

ISSUE_BRANCH = re.compile(r"(?<!\w)issue-([0-9]+)(?![^\W_])")
SECONDS_PER_DAY = 24 * 60 * 60


def remote_issue_branches(output, issue_states=None):
    """Return issue branches from `git ls-remote --heads` output."""
    branches = []
    for line in str(output or "").splitlines():
        fields = line.split()
        if len(fields) != 2 or not fields[0] or not fields[1].startswith("refs/heads/"):
            continue
        branch = fields[1][len("refs/heads/"):]
        if branch.startswith("pr-chain-"):
            continue
        match = ISSUE_BRANCH.search(branch)
        if not match or not _issue_number_boundaries_are_safe(branch, match):
            continue
        number = int(match.group(1))
        if number < 1:
            continue
        if issue_states is not None:
            state = issue_states.get(number, issue_states.get(str(number), ""))
            if isinstance(state, dict):
                state = state.get("state", "")
            if str(state).upper() != "OPEN":
                continue
        branches.append({"number": number, "branch": branch, "sha": fields[0]})
    return sorted(branches, key=lambda item: (item["number"], item["branch"]))


def _issue_number_boundaries_are_safe(branch, match):
    """Reject Unicode identifier continuations around the issue number; `_` is a known suffix delimiter."""
    before = branch[match.start() - 1] if match.start() else ""
    after = branch[match.end():match.end() + 1]
    before_continues = bool(before and ("a" + before).isidentifier())
    after_continues = bool(after and after != "_" and ("a" + after).isidentifier())
    return not before_continues and not after_continues


def _pr_state(pr):
    state = str(pr.get("state") or "").upper()
    if pr.get("merged") or pr.get("mergedAt") or pr.get("merged_at"):
        return "MERGED"
    return state or "UNKNOWN"


def _pr_number(pr):
    try:
        return int(pr.get("number") or 0)
    except (TypeError, ValueError):
        return 0


def _age_text(age):
    return f"{age / SECONDS_PER_DAY:.1f} days old"


def repository_pull_requests(pull_requests):
    """Keep PRs whose head branches come from this repository's remote branch list."""
    return [pr for pr in pull_requests or [] if not pr.get("isCrossRepository")]


def classify_issue_branches(branches, pull_requests, commit_ages, hold_days, issue_states=None):
    """Summarize matching branches and whether they should keep an open issue out of the build queue."""
    threshold = max(0.0, float(hold_days)) * SECONDS_PER_DAY
    states = issue_states or {}
    prs_by_branch = {}
    for pr in repository_pull_requests(pull_requests):
        name = pr.get("headRefName") or pr.get("head_ref")
        if name:
            prs_by_branch.setdefault(name, []).append(pr)

    statuses = {}
    for branch in branches:
        number = branch["number"]
        issue_state = states.get(number, states.get(str(number), "OPEN"))
        if isinstance(issue_state, dict):
            issue_state = issue_state.get("state", "OPEN")
        if str(issue_state).upper() != "OPEN":
            continue

        branch_name = branch["branch"]
        prs = prs_by_branch.get(branch_name, [])
        by_state = {}
        for pr in prs:
            by_state.setdefault(_pr_state(pr), []).append(pr)

        held = False
        merged = False
        age = commit_ages.get(branch.get("sha"))
        if by_state.get("OPEN"):
            pr = max(by_state["OPEN"], key=_pr_number)
            pr_number = _pr_number(pr)
            state = "OPEN"
            held = True
            reason = f"issue branch {branch_name} has OPEN PR #{pr_number} (OPEN)"
            summary = f"{branch_name}: Open PR #{pr_number} · Issue Open"
        elif by_state.get("MERGED"):
            pr = max(by_state["MERGED"], key=_pr_number)
            pr_number = _pr_number(pr)
            state = "MERGED"
            merged = True
            reason = f"issue branch {branch_name} has MERGED PR #{pr_number} (MERGED); issue remains open"
            summary = f"{branch_name}: Merged PR #{pr_number} · Issue Open"
        elif by_state.get("CLOSED"):
            pr = max(by_state["CLOSED"], key=_pr_number)
            pr_number = _pr_number(pr)
            state = "CLOSED"
            reason = None
            summary = f"{branch_name}: Closed PR #{pr_number} (CLOSED) · Issue Open"
        elif prs:
            pr = max(prs, key=_pr_number)
            pr_number = _pr_number(pr)
            state = _pr_state(pr)
            held = True
            reason = f"issue branch {branch_name} has PR #{pr_number} with state {state}; retaining the branch"
            summary = f"{branch_name}: PR #{pr_number} state {state} · Issue Open"
        else:
            pr_number = None
            state = "NO_PR"
            if age is not None:
                age = max(0.0, float(age))
            held = threshold > 0 and (age is None or age < threshold)
            if age is None:
                reason = (f"issue branch {branch_name} has no PR and its last commit age is unavailable; retaining the branch"
                          if held else None)
                detail = "no PR · last commit age unavailable"
            else:
                age_label = _age_text(age)
                reason = (f"issue branch {branch_name} has no PR and its last commit is {age_label} "
                          f"(hold: {hold_days:g} days)" if held else None)
                detail = f"no PR · last commit {age_label}"
            if threshold == 0:
                detail = "no PR · no-PR hold disabled"
            summary = f"{branch_name}: {detail} · Issue Open"

        entry = {
            **branch,
            "state": state,
            "pr": pr_number,
            "held": held,
            "merged": merged,
            "reason": reason,
            "summary": summary,
            "commit_age": age,
        }
        status = statuses.setdefault(number, {"held": False, "merged": False, "reason": None, "branches": []})
        status["held"] = status["held"] or held
        status["merged"] = status["merged"] or merged
        status["branches"].append(entry)

    for status in statuses.values():
        status["branches"].sort(key=lambda item: item["branch"])
        status["summary"] = " | ".join(item["summary"] for item in status["branches"])
        reason_order = {"OPEN": 0, "MERGED": 1, "UNKNOWN": 2, "NO_PR": 3}
        candidates = [item for item in status["branches"] if item["reason"]]
        if candidates:
            status["reason"] = min(candidates, key=lambda item: reason_order.get(item["state"], 2))["reason"]
    return statuses
