"""pr-chain report: how well the chain works, read from the ledger, the per-PR STATE files and main's git history.

Read-only: it writes nothing (no ledger row, no STATE, no GitHub call). Figures that come from a guess are marked
"(guess)" in the output: the rest-cause buckets, and the revert / bug-fix follow-up match, which reads commit subjects
and touched files on main and cannot know why a commit was made.

Entry point: bin/pr-chain report [--json] [--since YYYY-MM-DD] [--no-git] [--main BRANCH]
"""
from __future__ import annotations

import csv
import json
import math
import re
import statistics
import subprocess
import time
from collections import Counter, defaultdict
from pathlib import Path

FOLLOWUP_DAYS = 14  # a fix commit on main this soon after a merge, touching the PR's files, counts as a follow-up (guess)
HOT_FILE_COMMITS = 8  # a file touched by more commits than this in the history is too shared to link a fix to one PR (guess)
DAY = 86400


def _epoch(ts):
    """Ledger rows carry local wall-clock time (time.strftime, no zone). mktime reads it in this machine's zone."""
    try:
        return time.mktime(time.strptime(ts, "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError, OverflowError):
        return None


def _pr(v):
    """Ledger rows hold a positive PR number as an int or a string of digits."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if v > 0 else None
    if isinstance(v, str) and v.isascii() and v.isdigit() and len(v) <= 18:  # "²" and 5000-digit strings make int() raise
        return int(v) or None
    return None


def load_ledger(path):
    """(rows, bad_lines). A torn or hand-edited line is counted, never fatal."""
    rows, bad = [], 0
    p = Path(path)
    if not p.exists():
        return rows, bad
    with open(p, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if isinstance(r, dict):
                rows.append(r)
            else:
                bad += 1
    return rows, bad


def load_states(work):
    """{pr: STATE dict} for every prs/<n>/STATE.json that parses."""
    out = {}
    for sp in Path(work, "prs").glob("*/STATE.json"):
        if not sp.parent.name.isdigit():
            continue
        try:
            state = json.loads(sp.read_text())
            if isinstance(state, dict):
                out[int(sp.parent.name)] = state
        except (OSError, ValueError):
            continue
    return out


# Rest causes, bucketed from the `why` text of a RESTING end row (guess: the buckets are this file's, not the chain's).
REST_CAUSES = [
    ("same findings twice", re.compile(r"same findings", re.I)),
    ("fixer produced nothing usable", re.compile(r"nothing usable", re.I)),
    ("round cap reached", re.compile(r"round cap", re.I)),
    ("conflict with main", re.compile(r"conflict", re.I)),
    ("UI review failed", re.compile(r"\bUI\b", re.I)),
    ("audit failed on moved head", re.compile(r"audit of the moved head", re.I)),
    ("landing fixer pushed", re.compile(r"landing fixer", re.I)),
]


# ERROR end rows are script exceptions. Most are the chain's own plumbing, not the PR's code (guess: buckets are this file's).
ERROR_CAUSES = [
    ("fold: train worktree dirty", re.compile(r"train worktree is dirty", re.I)),
    ("fold: PR still open against a base", re.compile(r"is OPEN against", re.I)),
    ("git worktree add failed", re.compile(r"worktree add", re.I)),
    ("disk full", re.compile(r"No space left", re.I)),
    ("tests failed in fold", re.compile(r"short test summary|pytest", re.I)),
    ("gh/GitHub call failed", re.compile(r"GraphQL|gh pr", re.I)),
]


def _cause(table, why):
    if not isinstance(why, str):
        return "other"
    for name, rx in table:
        if rx.search(why):
            return name
    return "other"


def rest_cause(why):
    return _cause(REST_CAUSES, why)


def error_cause(why):
    return _cause(ERROR_CAUSES, why)


def _median(xs):
    return round(statistics.median(xs), 1) if xs else None


def _mean(xs):
    return round(statistics.fmean(xs), 1) if xs else None


def build(rows, states=None, commits=None, since=None):
    """The report as a plain dict. `rows` is the ledger in file order, `states` {pr: STATE}, `commits` the output of
    git_history() or None when git was not read. `since` is an epoch: rows older than it are ignored."""
    states = {n: st for n, st in (states or {}).items() if isinstance(st, dict)}
    if since is not None:
        rows = [r for r in rows if (_epoch(r.get("ts")) or 0) >= since]

    by_pr = defaultdict(list)
    for r in rows:
        n = _pr(r.get("pr"))
        if n is not None:
            by_pr[n].append(r)

    final, attempts = {}, Counter()
    for n, rs in by_pr.items():
        for r in rs:
            status = r.get("status")
            if r.get("stage") == "end" and isinstance(status, str) and status:
                attempts[status] += 1
                final[n] = r  # the last end row is where the PR was left
    end_mix = Counter(r["status"] for r in final.values())

    stale = sorted(n for n, st in states.items() if n in final and st.get("status") and st["status"] != final[n]["status"])

    merged = []
    for n in sorted(final):
        if final[n]["status"] != "MERGED":
            continue
        rs = by_pr[n]
        reviews = {
            r["round"] for r in rs
            if r.get("stage") == "verdict" and r.get("kind") == "review"
            and isinstance(r.get("round"), int) and not isinstance(r.get("round"), bool) and r["round"] > 0
        }
        agent_secs = 0.0
        for r in rs:
            if r.get("stage") == "agent":
                try:
                    raw_secs = r.get("secs")
                    if isinstance(raw_secs, bool):
                        continue
                    secs = float(raw_secs or 0)
                    if math.isfinite(secs) and math.isfinite(agent_secs + secs):
                        agent_secs += secs
                except (TypeError, ValueError, OverflowError):
                    continue
        first = next((_epoch(r.get("ts")) for r in rs if _epoch(r.get("ts"))), None)
        end = _epoch(final[n].get("ts"))
        merged.append({
            "pr": n,
            "review_rounds": len(reviews),
            "agent_min": round(agent_secs / 60, 1),
            "wall_min": round((end - first) / 60, 1) if first and end else None,
            "rests": sum(1 for r in rs if r.get("stage") == "end" and r.get("status") == "RESTING"),
        })

    rests, errors = [], Counter()
    for n in sorted(by_pr):
        for r in by_pr[n]:
            if r.get("stage") != "end":
                continue
            if r.get("status") == "RESTING":
                why = r.get("why")
                why = why[:160] if isinstance(why, str) else ""
                ts = r.get("ts")
                rests.append({"pr": n, "ts": ts if _epoch(ts) is not None else None, "cause": rest_cause(r.get("why")), "why": why})
            elif r.get("status") == "ERROR":
                errors[error_cause(r.get("why"))] += 1

    out = {
        "rows": len(rows),
        "first_ts": next((r.get("ts") for r in rows if _epoch(r.get("ts")) is not None), None),
        "last_ts": next((r.get("ts") for r in reversed(rows) if _epoch(r.get("ts")) is not None), None),
        "prs_seen": len(by_pr),
        "prs_with_end": len(final),
        "merge_rate": len(merged) / len(final) if final else None,
        "end_mix": dict(end_mix.most_common()),
        "end_rows": dict(attempts.most_common()),
        "merged": merged,
        "merged_summary": {
            "count": len(merged),
            "review_rounds_median": _median([m["review_rounds"] for m in merged]),
            "review_rounds_mean": _mean([m["review_rounds"] for m in merged]),
            "agent_min_median": _median([m["agent_min"] for m in merged]),
            "agent_min_mean": _mean([m["agent_min"] for m in merged]),
            "wall_min_median": _median([m["wall_min"] for m in merged if m["wall_min"] is not None]),
        },
        "rests": {
            "total": len(rests),
            "prs": len({r["pr"] for r in rests}),
            "causes": dict(Counter(r["cause"] for r in rests).most_common()),
            "items": rests,
        },
        "errors": {"total": sum(errors.values()), "causes": dict(errors.most_common())},
        "data_checks": {
            "state_files": len(states),
            "state_vs_ledger_mismatch": stale,
            "ledger_prs_without_state": sorted(set(final) - set(states))[:50] if states else None,
            "rows_on_non_pr_keys": sum(1 for r in rows if r.get("pr") is not None and _pr(r.get("pr")) is None),
        },
        "followups": None,
    }
    if commits is not None:
        out["followups"] = followups(merged_prs=[m["pr"] for m in merged], merged_ts={m["pr"]: _epoch(final[m["pr"]].get("ts")) for m in merged}, commits=commits)
    return out


def git_history(checkout, branch="main", since=None):
    """Commits on `branch` (first parent), newest first: [{sha, epoch, subject, files}]. None if git cannot read it."""
    cmd = ["git", "-C", str(checkout), "log", "--first-parent", "--name-only", "--format=%x1e%H%x1f%ct%x1f%s"]
    if since:
        cmd.append(f"--since={since}")
    cmd.extend(["--end-of-options", branch])
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    out = []
    for block in p.stdout.split("\x1e"):
        if not block.strip():
            continue
        head, _, rest = block.partition("\n")
        parts = head.split("\x1f")
        if len(parts) != 3:
            continue
        sha, ct, subject = parts
        files = {f.strip() for f in rest.splitlines() if f.strip()}
        out.append({"sha": sha, "epoch": int(ct), "subject": subject, "files": files})
    return out


# A PR's commit on main: a squash ("Title (#N)") or a merge commit ("Merge pull request #N from owner/branch").
PR_COMMIT = re.compile(r"\(#(\d+)\)\s*$|^Merge pull request #(\d+)\b")
REVERT_PR = re.compile(r"#(\d+)\b")


def followups(merged_prs, merged_ts, commits):
    """Per merged PR: a revert on main, and fix commits within FOLLOWUP_DAYS that touch the PR's files (both guesses).
    The PR's own commit is the oldest commit on main that carries its number (squash or merge commit).
    Files touched by more than HOT_FILE_COMMITS commits are ignored for the match: a shared file links everything."""
    touched = Counter(f for c in commits for f in c["files"])
    hot = {f for f, k in touched.items() if k > HOT_FILE_COMMITS}
    by_number = {}
    for c in reversed(commits):  # oldest first: the commit that first landed the number is the PR's own
        m = PR_COMMIT.search(c["subject"])
        if m and not c["subject"].startswith("Revert"):
            by_number.setdefault(int(m.group(1) or m.group(2)), c)
    reverts = defaultdict(list)
    for c in commits:
        if c["subject"].startswith("Revert"):
            for m in REVERT_PR.finditer(c["subject"]):
                reverts[int(m.group(1))].append(c["sha"][:10])
    res = []
    for n in merged_prs:
        commit = by_number.get(n)
        item = {"pr": n, "commit": commit["sha"][:10] if commit else None, "reverted_by": reverts.get(n, []), "fix_followups": []}
        t0 = merged_ts.get(n) or (commit["epoch"] if commit else None)
        if commit and t0:
            files = commit["files"] - hot
            for c in commits:
                if c is commit or not (t0 < c["epoch"] <= t0 + FOLLOWUP_DAYS * DAY):
                    continue
                if files and re.search(r"\bfix", c["subject"], re.I) and (c["files"] - hot) & files:
                    item["fix_followups"].append({"sha": c["sha"][:10], "subject": c["subject"][:100]})
        res.append(item)
    return {
        "window_days": FOLLOWUP_DAYS,
        "hot_file_commits": HOT_FILE_COMMITS,
        "merged_with_commit": sum(1 for r in res if r["commit"]),
        "reverted": sum(1 for r in res if r["reverted_by"]),
        "with_fix_followup": sum(1 for r in res if r["fix_followups"]),
        "items": [r for r in res if r["reverted_by"] or r["fix_followups"]],
    }


def render(rep):
    L = []
    add = L.append
    add(f"pr-chain report: {rep['rows']} ledger rows, {rep['first_ts']} .. {rep['last_ts']}, {rep['prs_seen']} PRs seen, "
        f"{rep['prs_with_end']} with an end state")
    add("")
    add("End state per PR (last end row for each PR; a PR's retries are not counted here)")
    for k, v in rep["end_mix"].items():
        add(f"  {k:14} {v}")
    add("End rows, retries included: " + ", ".join(f"{k} {v}" for k, v in rep["end_rows"].items()))
    add("")
    ms = rep["merged_summary"]
    add(f"Merged PRs: {ms['count']}")
    if rep["merge_rate"] is None:
        add("Merge rate: n/a")
    else:
        add(f"Merge rate: {rep['merge_rate']:.0%} ({ms['count']} of {rep['prs_with_end']})")
    add(f"  review rounds per PR   median {ms['review_rounds_median']}   mean {ms['review_rounds_mean']}")
    add(f"  agent minutes per PR   median {ms['agent_min_median']}   mean {ms['agent_min_mean']}  (sum of agent runs)")
    add(f"  wall minutes per PR    median {ms['wall_min_median']}  (first ledger row to merge; includes waiting, guess for multi-run PRs)")
    add("")
    rs = rep["rests"]
    add(f"Rests (RESTING end rows, retries included): {rs['total']} across {rs['prs']} PRs. Causes (guess: bucketed from the why text):")
    for k, v in rs["causes"].items():
        add(f"  {k:32} {v}")
    add("")
    fu = rep["followups"]
    if fu is None:
        add("Reverts and fix follow-ups: not read (no git checkout, or --no-git)")
    else:
        add(f"Reverts and fix follow-ups (guess: subject and file match on main, {fu['window_days']}-day window)")
        add(f"  merged PRs matched to a commit: {fu['merged_with_commit']}; reverted: {fu['reverted']}; "
            f"with a fix follow-up: {fu['with_fix_followup']}")
        for it in fu["items"][:40]:
            tags = []
            if it["reverted_by"]:
                tags.append("reverted by " + ", ".join(it["reverted_by"]))
            if it["fix_followups"]:
                tags.append(f"{len(it['fix_followups'])} fix commit(s): " + "; ".join(f["sha"] for f in it["fix_followups"][:3]))
            add(f"  #{it['pr']}: " + " | ".join(tags))
    add("")
    er = rep["errors"]
    add(f"Script errors (ERROR end rows, retries included): {er['total']} (guess: buckets from the why text)")
    for k, v in er["causes"].items():
        add(f"  {k:36} {v}")
    add("")
    dc = rep["data_checks"]
    add(f"Data checks: {dc['state_files']} STATE files; STATE status differs from the ledger's last end row for "
        f"PRs {dc['state_vs_ledger_mismatch'][:20] or 'none'}; rows on non-PR keys (issue builds, scout): {dc['rows_on_non_pr_keys']}")
    return "\n".join(L) + "\n"


PROJECT_COLUMNS = ("issue", "pr", "size", "model", "role", "effort_actual_seconds", "effort_estimate_seconds",
                   "cost_actual_usd", "cost_estimate_usd", "cost_status", "outcome", "rework")


def project_rows(rows):
    """Agent-level project spend rows. Unrecorded estimates, sizes, and costs stay explicitly unknown."""
    def valid_number(value):
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        try:
            return value >= 0 and math.isfinite(value)
        except OverflowError:
            return False

    issues_by_pr = {}
    prs_by_issue = {}
    issue_agent_prs = {}
    pending_issue_agents = {}
    ended_issue_agents = set()
    started_issues = set()
    started_issue_agents = set()
    outcomes = {}
    review_fails = set()
    fixes = set()
    agents = []
    for row_index, row in enumerate(rows):
        raw_pr = row.get("pr")
        pr = _pr(raw_pr)
        key = pr if pr is not None else raw_pr if isinstance(raw_pr, str) else None
        issue_key = raw_pr[1:] if isinstance(raw_pr, str) and raw_pr.startswith("i") else None
        valid_issue_key = issue_key is not None and issue_key.isascii() and issue_key.isdigit() and len(issue_key) <= 18
        issue = row.get("issue")
        if row.get("stage") == "build" and isinstance(issue, int) and not isinstance(issue, bool):
            if pr is not None:
                issues_by_pr[pr] = issue
                prs_by_issue.setdefault(issue, set()).add(pr)
                for agent_index in pending_issue_agents.pop(issue, []):
                    issue_agent_prs[agent_index] = pr
            elif valid_issue_key:
                issues_by_pr[raw_pr] = issue
        elif valid_issue_key:
            issues_by_pr[raw_pr] = int(issue_key)
        if row.get("stage") in ("issue-start", "issue-end") and isinstance(issue, int) and not isinstance(issue, bool):
            ended_issue_agents.update(pending_issue_agents.pop(issue, []))
            if row.get("stage") == "issue-start":
                started_issues.add(issue)
            else:
                started_issues.discard(issue)
        if row.get("stage") in ("end", "shared-end") and pr is not None:
            outcomes[pr] = row.get("status") if isinstance(row.get("status"), str) else "unknown"
        if key and row.get("stage") == "verdict" and row.get("kind") == "review" and row.get("verdict") == "FAIL":
            review_fails.add(key)
        if key and row.get("stage") in ("fix", "ui-fix", "land-fix"):
            fixes.add(key)
        if row.get("stage") == "agent":
            agents.append((row_index, row))
            if valid_issue_key:
                agent_issue = int(issue_key)
                pending_issue_agents.setdefault(agent_issue, []).append(row_index)
                if agent_issue in started_issues:
                    started_issue_agents.add(row_index)
    result = []
    for row_index, row in agents:
        raw_pr = row.get("pr")
        pr = _pr(raw_pr)
        key = pr if pr is not None else raw_pr if isinstance(raw_pr, str) else None
        issue = issues_by_pr.get(key, "unknown")
        if pr is None and isinstance(issue, int) and not isinstance(issue, bool):
            pr = issue_agent_prs.get(row_index)
            if pr is None and row_index not in ended_issue_agents and row_index not in started_issue_agents:
                linked_prs = prs_by_issue.get(issue, set())
                if len(linked_prs) == 1:
                    pr = next(iter(linked_prs))
            if pr is not None:
                key = pr
                issue = issues_by_pr.get(pr, issue)
        actual_cost = row.get("cost")
        secs = row.get("secs")
        result.append({
            "issue": issue, "pr": pr if pr is not None else "unknown",
            "size": "unknown", "model": row.get("model") or "unknown", "role": row.get("role") or "unknown",
            "effort_actual_seconds": secs if valid_number(secs) else "unknown",
            "effort_estimate_seconds": "unknown", "cost_actual_usd": actual_cost if valid_number(actual_cost) else "unknown",
            "cost_estimate_usd": "unknown", "cost_status": "known" if valid_number(actual_cost) else "unknown",
            "outcome": outcomes.get(pr, "unknown"), "rework": "true" if key in review_fails or key in fixes else "false",
        })
    return result


def render_project_markdown(rows):
    outcomes = {row["pr"]: row["outcome"] for row in rows if row["pr"] != "unknown" and row["outcome"] != "unknown"}
    success = sum(value == "MERGED" for value in outcomes.values())
    rework = {row["pr"] for row in rows if row["pr"] in outcomes and row["rework"] == "true"}
    total = len(outcomes)
    def rate(count):
        return f"{count} of {total} ({count / total:.0%})" if total else "n/a"
    lines = ["# Project report", "", f"Success rate: {rate(success)}", f"Rework rate: {rate(len(rework))}",
             f"Unknown actual costs: {sum(row['cost_status'] == 'unknown' for row in rows)} agent runs", ""]
    by_issue = defaultdict(list)
    for row in rows:
        by_issue[row["issue"]].append(row)
    lines.extend(["## By issue", ""])
    for issue, items in sorted(by_issue.items(), key=lambda pair: str(pair[0])):
        known_costs = [row["cost_actual_usd"] for row in items if isinstance(row["cost_actual_usd"], (int, float))]
        cost = sum(known_costs)
        actual_spend = f"${cost:.4f}" if known_costs else "unknown"
        unknown = sum(row["cost_status"] == "unknown" for row in items)
        known_effort = [row["effort_actual_seconds"] for row in items if isinstance(row["effort_actual_seconds"], (int, float))]
        effort = f"{sum(known_effort)}s" if known_effort else "unknown"
        lines.append(f"- Issue #{issue}: {len(items)} agent runs; actual effort {effort}; actual spend {actual_spend}; {unknown} unknown costs; estimates and size unknown")
    by_model = defaultdict(list)
    for row in rows:
        by_model[row["model"]].append(row)
    lines.extend(["", "## By model and role", ""])
    for model, items in sorted(by_model.items()):
        for role in sorted({row["role"] for row in items}):
            group = [row for row in items if row["role"] == role]
            known_costs = [row["cost_actual_usd"] for row in group if isinstance(row["cost_actual_usd"], (int, float))]
            cost = sum(known_costs)
            actual_spend = f"${cost:.4f}" if known_costs else "unknown"
            known_effort = [row["effort_actual_seconds"] for row in group if isinstance(row["effort_actual_seconds"], (int, float))]
            effort = f"{sum(known_effort)}s" if known_effort else "unknown"
            unknown = sum(row["cost_status"] == "unknown" for row in group)
            lines.append(f"- {model} / {role}: {len(group)} runs; actual effort {effort}; actual spend {actual_spend}; {unknown} unknown costs")
    return "\n".join(lines) + "\n"


def run(work, *, as_json=False, since_days=None, checkout=None, branch="main", use_git=True, out=None, export=None):
    """What `bin/pr-chain report` runs. Returns the process exit code."""
    import sys
    if since_days is not None and since_days < 0:
        raise ValueError("since_days must be zero or greater")
    since = None
    if since_days is not None:
        now = time.time()
        # Leave room for the 30-day git history margin and local time zones.
        # Ledger timestamps cannot represent dates before year 1.
        if since_days * DAY <= now + 62135596800 - 32 * DAY:
            since = now - since_days * DAY
    out = out or sys.stdout
    rows, bad = load_ledger(Path(work, "ledger.jsonl"))
    if export:
        if since is not None:
            rows = [row for row in rows if (_epoch(row.get("ts")) or 0) >= since]
        project = project_rows(rows)
        if export == "csv":
            writer = csv.DictWriter(out, fieldnames=PROJECT_COLUMNS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(project)
        else:
            out.write(render_project_markdown(project))
        return 0
    rep_commits = None
    if use_git and checkout:
        since_arg = time.strftime("%Y-%m-%d", time.localtime(since - 30 * DAY)) if since else None
        rep_commits = git_history(checkout, branch, since_arg)
    rep = build(rows, load_states(work), commits=rep_commits, since=since)
    rep["bad_ledger_lines"] = bad
    if as_json:
        out.write(json.dumps(rep, indent=1, default=str) + "\n")
    else:
        out.write(render(rep))
        if bad:
            out.write(f"({bad} ledger line(s) did not parse and were skipped)\n")
    return 0
