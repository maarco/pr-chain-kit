#!/usr/bin/env python3
"""pr-chain report (chain/report.py): end states, rounds, minutes, rests, reverts and follow-ups from fixture rows.
One test builds a real git repo to check the git reader. No agents, no gh."""
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import report  # noqa: E402

fails = []
def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)

def ts(day, hh=0, mm=0):
    return f"2026-11-{day:02d}T{hh:02d}:{mm:02d}:00"

ROWS = [
    # PR 10: two review rounds, one rest, then merged
    {"pr": 10, "stage": "agent", "role": "review", "secs": 120, "ts": ts(9, 0, 0)},
    {"pr": 10, "stage": "verdict", "kind": "review", "round": 1, "verdict": "FAIL", "ts": ts(9, 0, 3)},
    {"pr": 10, "stage": "agent", "role": "fix", "secs": 300, "ts": ts(9, 0, 10)},
    {"pr": 10, "stage": "verdict", "kind": "review", "round": 2, "verdict": "PASS", "ts": ts(9, 1, 0)},
    {"pr": 10, "stage": "verdict", "kind": "gate", "round": 2, "verdict": "PASS", "ts": ts(9, 1, 1)},
    {"pr": 10, "stage": "end", "status": "RESTING", "why": "the same findings came back two rounds in a row", "ts": ts(9, 2, 0)},
    {"pr": 10, "stage": "end", "status": "MERGED", "why": "MERGED", "ts": ts(9, 12, 0)},
    # PR "11" written as a string in one stage; ends CI-RED then RESTING; never merged
    {"pr": "11", "stage": "push", "round": 1, "ts": ts(10, 0, 0)},
    {"pr": "11", "stage": "end", "status": "CI-RED", "why": "", "ts": ts(10, 1, 0)},
    {"pr": "11", "stage": "end", "status": "RESTING", "why": "fixer produced nothing usable: fixer said NO-REPORT", "ts": ts(10, 2, 0)},
    {"pr": "11", "stage": "end", "status": "AWAIT-HUMAN", "why": "", "ts": ts(11, 0, 0)},
    # PR 12: merged, reverted later; PR 13: merged, one fix follow-up
    {"pr": 12, "stage": "agent", "role": "review", "secs": 60, "ts": ts(12, 0, 0)},
    {"pr": 12, "stage": "end", "status": "MERGED", "why": "MERGED", "ts": ts(12, 0, 30)},
    {"pr": 13, "stage": "agent", "role": "review", "secs": 60, "ts": ts(12, 1, 0)},
    {"pr": 13, "stage": "end", "status": "MERGED", "why": "MERGED", "ts": ts(12, 1, 30)},
    {"stage": "doctor", "kind": "stale-state", "ts": ts(12, 2, 0)},   # no PR: ignored
    {"pr": "x", "stage": "end", "status": "ERROR", "ts": ts(12, 2, 1)},  # not a number: counted in data checks
]

# Commits on main, newest first, as git_history() returns them.
COMMITS = [
    {"sha": "c4" * 20, "epoch": 0, "subject": "Fix crash in landing (#14)", "files": {"src/b.py"}},
    {"sha": "c3" * 20, "epoch": 0, "subject": 'Revert "Add thing (#12)"', "files": {"src/a.py"}},
    {"sha": "c2" * 20, "epoch": 0, "subject": "Add thing (#12)", "files": {"src/a.py"}},
    {"sha": "c1" * 20, "epoch": 0, "subject": "Add other (#13)", "files": {"src/b.py"}},
]
# Put commit times on the same local clock the ledger uses: the merge of 13 at day 12 01:30, the fix a week later.
COMMITS[0]["epoch"] = int(report._epoch(ts(19)))
COMMITS[1]["epoch"] = int(report._epoch(ts(13)))
COMMITS[2]["epoch"] = int(report._epoch(ts(12, 0, 30)))
COMMITS[3]["epoch"] = int(report._epoch(ts(12, 1, 30)))

check("offset ledger timestamps retain their UTC instant", report._epoch("2026-11-01T01:10:00-0500"), 1793513400.0)

rep = report.build(ROWS, states={10: {"status": "MERGED"}, 11: {"status": "WAITING-CI"}}, commits=COMMITS)
check("pr string coerced: 11 is one PR", rep["end_mix"].get("AWAIT-HUMAN"), 1)
check("end mix uses last end row per PR", rep["end_mix"], {"MERGED": 3, "AWAIT-HUMAN": 1})
merge_rate_rows = [
    {"pr": 1, "stage": "end", "status": "MERGED", "ts": ts(1)},
    {"pr": 2, "stage": "end", "status": "RESTING", "ts": ts(2)},
]
merge_rate_rep = report.build(merge_rate_rows, commits=None)
check("merge rate: one merged of two final outcomes", merge_rate_rep.get("merge_rate"), 0.5)
check("merge rate: existing merged count remains one", merge_rate_rep["merged_summary"]["count"], 1)
check("merge rate: final outcome total remains two", merge_rate_rep["prs_with_end"], 2)
check("merge rate rendered with counts", "Merge rate: 50% (1 of 2)" in report.render(merge_rate_rep), True)

# Coordinated runs use shared-end; the two report formats must agree.
shared_only = [{"pr": 70, "stage": "shared-end", "status": "MERGED", "ts": ts(1)}]
shared_rep = report.build(shared_only, commits=None)
check("shared-end: final outcome is counted",
      (shared_rep["prs_seen"], shared_rep["prs_with_end"], shared_rep["end_mix"], shared_rep["merge_rate"]),
      (1, 1, {"MERGED": 1}, 1.0))
check("shared-end: merged entry is included", [x["pr"] for x in shared_rep["merged"]], [70])

mixed_ends = [
    {"pr": 71, "stage": "agent", "role": "review", "secs": 60, "ts": ts(1)},
    {"pr": 71, "stage": "end", "status": "RESTING", "ts": ts(2)},
    {"pr": 71, "stage": "shared-end", "status": "RESTING", "ts": ts(3)},
    {"pr": 71, "stage": "shared-end", "status": "MERGED", "ts": ts(4)},
    {"pr": 72, "stage": "shared-end", "status": "MERGED", "ts": ts(1)},
    {"pr": 72, "stage": "end", "status": "ERROR", "ts": ts(5)},
    {"pr": 73, "stage": "shared-end", "status": "ERROR", "ts": ts(5)},
    {"pr": 74, "stage": "shared-start", "status": "MERGED", "ts": ts(6)},
    {"pr": 74, "stage": "shared-end", "status": "", "ts": ts(7)},
    {"pr": 74, "stage": "shared-end", "status": None, "ts": ts(8)},
    {"pr": 75, "stage": ["end"], "status": "MERGED", "ts": ts(9)},
]
mixed_rep = report.build(mixed_ends, commits=None)
check("mixed end stages: last valid outcome is used",
      (mixed_rep["prs_seen"], mixed_rep["prs_with_end"], mixed_rep["end_mix"], mixed_rep["merge_rate"]),
      (5, 3, {"ERROR": 2, "MERGED": 1}, 1 / 3))
check("mixed end stages: attempts count each valid end row", mixed_rep["end_rows"],
      {"RESTING": 2, "MERGED": 2, "ERROR": 2})
check("shared-end rest events counted with regular end events", mixed_rep["rests"]["total"], 2)
check("merged PR counts shared rests as well", [x["rests"] for x in mixed_rep["merged"] if x["pr"] == 71], [2])
check("shared-end errors counted with regular end errors", mixed_rep["errors"]["total"], 2)
check("project and regular report agree on shared terminal outcome",
      (report.project_rows(mixed_ends)[0]["outcome"], [x["pr"] for x in mixed_rep["merged"]]),
      ("MERGED", [71]))
check("shared-end rendered merge rate", "Merge rate: 33% (1 of 3)" in report.render(mixed_rep), True)

for zero_key in (0, "0", "000"):
    zero_row = {"pr": zero_key, "stage": "end", "status": "MERGED", "ts": ts(1)}
    zero_rep = report.build([zero_row], commits=None)
    check(f"zero PR key excluded: {zero_key!r}",
          (zero_rep["prs_seen"], zero_rep["prs_with_end"], zero_rep["merge_rate"], zero_rep["merged"],
           zero_rep["data_checks"]["rows_on_non_pr_keys"]), (0, 0, None, [], 1))
    mixed = report.build(merge_rate_rows + [zero_row], commits=None)
    check(f"zero PR key does not affect merge rate: {zero_key!r}",
          (mixed["prs_seen"], mixed["prs_with_end"], mixed["merge_rate"]), (2, 2, 0.5))
    project = report.project_rows([{"pr": zero_key, "stage": "agent"}, zero_row])
    check(f"zero PR key has unknown project outcome: {zero_key!r}",
          (project[0]["pr"], project[0]["outcome"]), ("unknown", "unknown"))
negative_pr = report.build([{"pr": -7, "stage": "end", "status": "MERGED", "ts": ts(1)}])
check("negative integer PR key is ignored",
      (negative_pr["prs_seen"], negative_pr["prs_with_end"], negative_pr["end_mix"], negative_pr["merged"]),
      (0, 0, {}, []))
for odd_key in ("9" * 5000, "\u00b2", "\u0661"):
    odd_rep = report.build([{"pr": odd_key, "stage": "end", "status": "MERGED", "ts": ts(1)}])
    check(f"odd digit-string PR key is not a PR: {odd_key[:6]!r}", odd_rep["prs_seen"], 0)
# Rests and errors count every end row, like "End rows": a PR that rested, then merged, still rested once
rested_then_merged = report.build([{"pr": 77, "stage": "end", "status": "RESTING", "ts": ts(1)},
                                   {"pr": 77, "stage": "end", "status": "MERGED", "ts": ts(2)}])
check("rest before a merge is still one rest event", rested_then_merged["rests"]["total"], 1)
check("rests line says retries are included", "Rests (RESTING end rows, retries included): 1 across 1 PRs." in report.render(rested_then_merged), True)
check("non-PR key counted, not a PR", rep["data_checks"]["rows_on_non_pr_keys"], 1)
check("ERROR on a non-PR key is not counted", rep["errors"], {"total": 0, "causes": {}})
check("ERROR cause: dirty train worktree", report.error_cause("fold.py failed rc=3: STOP: train worktree is dirty; finish"), "fold: train worktree dirty")
check("retries counted in end_rows", rep["end_rows"].get("RESTING"), 2)
m = {x["pr"]: x for x in rep["merged"]}
check("PR 10 review rounds from verdict rows", m[10]["review_rounds"], 2)
check("PR 10 agent minutes", m[10]["agent_min"], 7.0)
check("PR 10 wall minutes", m[10]["wall_min"], 12 * 60 - 0)
check("PR 10 rests", m[10]["rests"], 1)
check("rest cause bucket", rep["rests"]["causes"], {"same findings twice": 1, "fixer produced nothing usable": 1})
check("state mismatch: PR 11 STATE vs ledger", rep["data_checks"]["state_vs_ledger_mismatch"], [11])
fu = rep["followups"]
check("revert detected on PR 12", [i["reverted_by"] for i in fu["items"] if i["pr"] == 12], [["c3" * 5]])
check("fix follow-up on PR 13 touching its file", [len(i["fix_followups"]) for i in fu["items"] if i["pr"] == 13], [1])
check("merged PRs matched to a commit", fu["merged_with_commit"], 2)
check("merge-commit subject maps to its PR", report.followups([21], {21: 0}, [{"sha": "d" * 40, "epoch": 5, "subject": "Merge pull request #21 from owner/fix/x", "files": {"a"}}])["merged_with_commit"], 1)
check("PR's own commit is the oldest with its number", report.followups([13], {13: report._epoch(ts(12, 1, 30))}, COMMITS)["items"][0]["commit"], "c1" * 5)

# A shared file touched by many commits does not link a fix to a PR
busy = [{"sha": f"{i:040x}", "epoch": 10 + i, "subject": f"Touch shared (#{100 + i})", "files": {"shared.py"}} for i in range(report.HOT_FILE_COMMITS + 2)]
busy.append({"sha": "f" * 40, "epoch": 100, "subject": "Fix something (#999)", "files": {"shared.py"}})
busy.append({"sha": "e" * 40, "epoch": 50, "subject": "Own change (#500)", "files": {"shared.py"}})
hot_fu = report.followups([500], {500: 50}, sorted(busy, key=lambda c: -c["epoch"]))
check("hot file: fix on a shared file is not a follow-up", hot_fu["items"], [])

# Reader on a real repo: first-parent order, subjects, files
d = pathlib.Path(tempfile.mkdtemp(prefix="report--prc"))
try:
    import os
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "init", "-q", "-b", "main", str(d)], check=True, env=env)
    for name, body in [("a.py", "1\n"), ("b.py", "2\n")]:
        (d / name).write_text(body)
        subprocess.run(["git", "-C", str(d), "add", name], check=True, env=env)
        subprocess.run(["git", "-C", str(d), "-c", "commit.gpgsign=false", "commit", "-q", "-m", f"Add {name} (#7)"], check=True, env=env)
    hist = report.git_history(d, "main")
    check("git_history: two commits, newest first", [h["subject"] for h in hist], ["Add b.py (#7)", "Add a.py (#7)"])
    check("git_history: files per commit", hist[0]["files"], {"b.py"})
    check("git_history: missing branch gives None", report.git_history(d, "nope"), None)
finally:
    shutil.rmtree(d, ignore_errors=True)

# A flag-like --main value must not broaden the report to all refs.
d = pathlib.Path(tempfile.mkdtemp(prefix="report--prc-flag-main"))
try:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    subprocess.run(["git", "init", "-q", "-b", "main", str(d)], check=True, env=env)

    def git(*args):
        subprocess.run(["git", "-C", str(d), *args], check=True, env=env, stdout=subprocess.DEVNULL)

    def commit(name, branch=None):
        if branch:
            git("switch", "-qc", branch)
        (d / f"{name}.txt").write_text(name)
        git("add", f"{name}.txt")
        git("-c", "commit.gpgsign=false", "commit", "-q", "-m", f"Add {name} (#{13 if branch else 12})")

    commit("main")
    commit("feature", branch="feature")
    work = d / "work"
    work.mkdir()
    (work / "ledger.jsonl").write_text(json.dumps({
        "pr": 13, "stage": "end", "status": "MERGED", "ts": "2026-12-17T00:00:00",
    }) + "\n")
    output = io.StringIO()
    report.run(work, as_json=True, checkout=d, branch="--all", out=output)
    check("report: flag-like main branch does not broaden history", json.loads(output.getvalue())["followups"], None)
finally:
    shutil.rmtree(d, ignore_errors=True)

# Empty ledger and a no-git run must not crash
empty = report.build([], states={}, commits=None)
check("empty ledger: no merged PRs", empty["merged_summary"]["count"], 0)
check("empty ledger: merge rate is null", empty.get("merge_rate"), None)
check("empty ledger: merge rate renders n/a", "Merge rate: n/a" in report.render(empty), True)
check("empty ledger: no medians", empty["merged_summary"]["review_rounds_median"], None)
check("no git: followups None", empty["followups"], None)

# The CLI path: a fixture work folder, text and JSON
w = pathlib.Path(tempfile.mkdtemp(prefix="reportwork--prc"))
try:
    (w / "ledger.jsonl").write_text("\n".join(json.dumps(r) for r in ROWS) + "\nnot json\n")
    buf = io.StringIO()
    rc = report.run(w, use_git=False, out=buf)
    check("run: exit 0", rc, 0)
    check("run: text names merged count", "Merged PRs: 3" in buf.getvalue(), True)
    check("run: bad line noted", "did not parse" in buf.getvalue(), True)
    buf = io.StringIO()
    report.run(w, as_json=True, use_git=False, out=buf)
    check("run: json parses", json.loads(buf.getvalue())["merged_summary"]["count"], 3)
    (w / "ledger.jsonl").write_text("\n".join(json.dumps(r) for r in merge_rate_rows) + "\n")
    buf = io.StringIO()
    report.run(w, as_json=True, use_git=False, out=buf)
    check("run: json includes merge rate", json.loads(buf.getvalue()).get("merge_rate"), 0.5)
    for export in (None, "csv", "markdown"):
        try:
            report.run(w, since_days=-1, export=export, use_git=False, out=io.StringIO())
            error = None
        except ValueError as exc:
            error = str(exc)
        check(f"run: negative lookback rejected for {export or 'report'}",
              error, "since_days must be zero or greater")
finally:
    shutil.rmtree(w, ignore_errors=True)

# A fixed clock tests the --since cutoff without depending on the current date.
with tempfile.TemporaryDirectory(prefix="report-since--prc") as tmp:
    work = pathlib.Path(tmp)
    valid = [
        {"pr": 1, "stage": "end", "status": "MERGED", "ts": "2026-11-10T00:00:00"},
        {"pr": 2, "stage": "end", "status": "RESTING", "ts": "2026-11-09T23:59:59"},
        {"pr": 3, "stage": "end", "status": "RESTING"},
        {"pr": 4, "stage": "end", "status": "RESTING", "ts": "bad timestamp"},
        {"pr": 5, "stage": "push", "ts": "2026-11-11T00:00:00"},
    ]
    ledger = work / "ledger.jsonl"
    ledger.write_text("\n".join(json.dumps(r) for r in [*valid, [], 3, "x"]) + "\n", encoding="utf-8")
    rows, bad_lines = report.load_ledger(ledger)
    check("valid non-object JSON lines are counted as bad", bad_lines, 3)
    check("only object rows reach the report", rows, valid)
    if rows != valid:
        sys.exit(1)

    with patch.object(report.time, "time", return_value=report._epoch("2026-11-11T00:00:00")):
        buf = io.StringIO()
        rc = report.run(work, as_json=True, since_days=1, use_git=False, out=buf)
        window = json.loads(buf.getvalue())
        check("since: exit 0", rc, 0)
        check("since: boundary included and older or invalid dates excluded", window["prs_seen"], 2)
        check("since: boundary merge is the only final outcome", window["end_mix"], {"MERGED": 1})
        check("since: skipped ledger lines are reported", window["bad_ledger_lines"], 3)

        buf = io.StringIO()
        report.run(work, since_days=0, use_git=False, out=buf)
        check("since: only in-progress rows render merge rate n/a", "Merge rate: n/a" in buf.getvalue(), True)

# Hand-edited JSON can be structurally valid while carrying a bad duration.
try:
    malformed_secs = report.build([
        {"pr": 20, "stage": "agent", "secs": "oops", "ts": ts(20)},
        {"pr": 20, "stage": "end", "status": "MERGED", "ts": ts(20, 1)},
    ])
    got_agent_min = malformed_secs["merged"][0]["agent_min"]
except (TypeError, ValueError):
    got_agent_min = "crashed"
check("nonnumeric agent duration does not crash report", got_agent_min, 0.0)

# Valid JSON can still contain malformed field types after a hand edit. They must not crash
# the report or allow non-finite values into the JSON metrics.
try:
    bad_status = report.build([{"pr": 21, "stage": "end", "status": ["MERGED"], "ts": ts(20)}])
    got_bad_status = bad_status["prs_with_end"]
except (TypeError, ValueError):
    got_bad_status = "crashed"
check("malformed status is skipped", got_bad_status, 0)

try:
    bad_why = report.build([{"pr": 22, "stage": "end", "status": "RESTING", "why": ["manual"], "ts": ts(20)}])
    got_bad_why = bad_why["rests"]["causes"]
except (TypeError, ValueError):
    got_bad_why = "crashed"
check("malformed why is bucketed safely", got_bad_why, {"other": 1})

try:
    bad_round = report.build([
        {"pr": 24, "stage": "verdict", "kind": "review", "round": [1], "ts": ts(20)},
        {"pr": 24, "stage": "end", "status": "MERGED", "ts": ts(20, 1)},
    ])
    got_bad_round = bad_round["merged"][0]["review_rounds"]
except (TypeError, ValueError):
    got_bad_round = "crashed"
check("malformed review round is ignored", got_bad_round, 0)

try:
    infinite_secs = report.build([
        {"pr": 23, "stage": "agent", "secs": "Infinity", "ts": ts(20)},
        {"pr": 23, "stage": "end", "status": "MERGED", "ts": ts(20, 1)},
    ])
    got_finite_secs = infinite_secs["merged"][0]["agent_min"]
except (TypeError, ValueError, OverflowError):
    got_finite_secs = "crashed"
check("non-finite agent duration is ignored", got_finite_secs, 0.0)

try:
    malformed_work = pathlib.Path(tempfile.mkdtemp(prefix="report-state--prc"))
    (malformed_work / "prs/41").mkdir(parents=True)
    (malformed_work / "prs/41/STATE.json").write_text("[]")
    malformed_state = report.build(
        [{"pr": 41, "stage": "end", "status": "MERGED", "ts": ts(20)}],
        states=report.load_states(malformed_work),
    )
    got_state_count = malformed_state["data_checks"]["state_files"]
except (AttributeError, TypeError, ValueError):
    got_state_count = "crashed"
finally:
    shutil.rmtree(malformed_work, ignore_errors=True)
check("non-object STATE JSON is ignored", got_state_count, 0)

try:
    huge_secs = report.build([
        {"pr": 42, "stage": "agent", "secs": 10**400, "ts": ts(20)},
        {"pr": 42, "stage": "end", "status": "MERGED", "ts": ts(20, 1)},
    ])
    got_huge_secs = huge_secs["merged"][0]["agent_min"]
except (TypeError, ValueError, OverflowError):
    got_huge_secs = "crashed"
check("oversized agent duration is ignored", got_huge_secs, 0.0)

malformed_ts = report.build([
    {"pr": 43, "stage": "end", "status": "RESTING", "why": "manual", "ts": ["bad"]},
])
check("malformed timestamps do not leak into report fields", (malformed_ts["first_ts"], malformed_ts["last_ts"], malformed_ts["rests"]["items"][0]["ts"]), (None, None, None))

print("\nall ok" if not fails else f"\n{len(fails)} failed: {fails}")
sys.exit(1 if fails else 0)
