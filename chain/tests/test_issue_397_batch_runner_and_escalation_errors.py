"""Batch CI without an acquired runner and escalation startup/auth failures keep their real causes."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import types

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="issue-397--"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(WORK)
os.environ["PR_CHAIN_WT_ROOT"] = str(WORK / "wt")
loader = importlib.machinery.SourceFileLoader("prchain_issue_397", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
real_ledger = pc.ledger
pc.WORK, pc.LEDGER, pc.BATCH, pc.DRY = WORK, WORK / "ledger.jsonl", WORK / "batch.json", False
pc.REPO = "example-org/example-repo"
pc.LIM["ci_wait_max_minutes"] = 30
pc.log = lambda message: None


def ok_proc(stdout="", rc=0):
    return types.SimpleNamespace(returncode=rc, stdout=stdout, stderr="")


RUN_ID = "49349231497"
AGGREGATE_JOB = "151876825132"
DETAILS = f"https://github.com/{pc.REPO}/actions/runs/{RUN_ID}/job/{AGGREGATE_JOB}"
ROLLUP = [{"name": "ci/tests", "conclusion": "FAILURE", "detailsUrl": DETAILS}]


def jobs(unavailable=True, real_failure=False, bad_aggregate_step=False):
    aggregate_step = "Run tests" if bad_aggregate_step else "Fail unless every required test job passed"
    result = [
        {"id": int(AGGREGATE_JOB), "name": "ci/tests", "conclusion": "failure", "runner_id": 1001,
         "runner_name": "GitHub Actions 1001", "steps": [{"name": aggregate_step, "conclusion": "failure"}]},
        {"id": 151865560647, "name": "ci/agent-shell-sandbox-macos", "conclusion": "cancelled",
         "runner_id": 0 if unavailable else 1002, "runner_name": "" if unavailable else "GitHub Actions 1002",
         "labels": ["macos-15"], "steps": [] if unavailable else [{"name": "Set up job", "conclusion": "success"}]},
        {"id": 151865560199, "name": "ci/tests (beryl)", "conclusion": "failure" if real_failure else "success",
         "runner_id": 1003, "runner_name": "GitHub Actions 1003", "labels": ["ubuntu-latest"],
         "steps": [{"name": "Run unit test shard", "conclusion": "failure" if real_failure else "success"}]},
    ]
    return result


def diagnosis_for(job_rows, attempt=1, status="completed"):
    def api(*args):
        path = args[1]
        if path.endswith(f"/actions/runs/{RUN_ID}/jobs?per_page=100"):
            return {"jobs": job_rows}
        if path.endswith(f"/actions/runs/{RUN_ID}"):
            return {"run_attempt": attempt, "status": status}
        raise AssertionError(args)
    pc.gh_json = api
    return pc.batch_runner_diagnosis(["ci/tests"], ROLLUP)


# The first observation requests one rerun and persists its attempt before the next chain lap.
batch = {"pr": 900, "commit": "a" * 40, "base": "e" * 40, "branch": "merge-flow/batch",
         "opened": "2026-12-14T00:00:00Z", "heads": {"1": "c" * 40, "2": "d" * 40}, "queue": [], "held": []}
batch_calls = []
ledger_rows = []
state_updates = []
pc.ledger = lambda **row: ledger_rows.append(row)
pc.set_state = lambda pr, **fields: state_updates.append((pr, fields))
rows = []
base = "e" * 40
view = {"state": "OPEN", "isDraft": False, "headRefOid": batch["commit"], "baseRefName": pc.CFG.branch,
        "statusCheckRollup": ROLLUP}
current_jobs = [jobs()]
def batch_api(*args):
    if args[:2] == ("pr", "view"):
        return view
    path = args[1]
    if path.endswith(f"/actions/runs/{RUN_ID}/jobs?per_page=100"):
        return {"jobs": current_jobs[0]}
    if path.endswith(f"/actions/runs/{RUN_ID}"):
        return {"run_attempt": 1, "status": "completed"}
    raise AssertionError(args)
pc.gh_json = batch_api
def batch_sh(*args, **kwargs):
    if args[:3] == ("gh", "run", "rerun"):
        batch_calls.append(args)
        pending = json.loads(pc.BATCH.read_text())
        assert pending["runner_retry"]["status"] == "requesting"
        return ok_proc()
    batch_calls.append(args)
    return ok_proc(base if "rev-parse" in args else "")
pc.sh = batch_sh
saved, may_plan = pc.batch_open_step(batch, {1: "c" * 40, 2: "d" * 40},
                                     {1: {"gate_head": "c" * 40}, 2: {"gate_head": "d" * 40}},
                                     rows, {}, set())
assert may_plan is False
assert any(call[:3] == ("gh", "run", "rerun") and "--failed" in call for call in batch_calls), \
    "runnerless aggregate must request its bounded Actions retry instead of routing to a fixer"
assert saved["runner_retry"]["run_id"] == RUN_ID and saved["runner_retry"]["run_attempt"] == 1
assert saved["runner_retry"]["status"] == "requested"
assert json.loads(pc.BATCH.read_text())["runner_retry"]["run_id"] == RUN_ID
assert {(pr, fields["ci_reruns"].get(batch["heads"][str(pr)])) for pr, fields in state_updates} == {(1, 1), (2, 1)}
assert rows == []

batch_backup = pc.BATCH.read_bytes()
sh_backup, batch_close_backup = pc.sh, pc.batch_close
state_backups = {}
for pr in (1, 2):
    state_file = pc.state_path(pr)
    state_backups[state_file] = state_file.read_bytes() if state_file.exists() else None

try:
    for pr, fields in state_updates:
        state_file = pc.state_path(pr)
        state = json.loads(state_file.read_text()) if state_file.exists() else {}
        state.update(fields)
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(state))

    pc.gh_json = lambda *_args: {"status": "completed", "conclusion": "failure", "run_attempt": 1}
    retry_count = len(batch_calls)
    pc.sh = lambda *args, **_kwargs: (batch_calls.append(args), ok_proc())[1]
    pc.batch_close = lambda *_args: False
    ordinary_red = pc.batch_red(saved, ["ci/tests"], ROLLUP, {1: "c" * 40, 2: "d" * 40}, rows)
    assert ordinary_red["red"]["queue"] == [[1], [2]]
    assert len(batch_calls) == retry_count, "the ordinary red path must honor the runnerless retry budget"
finally:
    pc.BATCH.write_bytes(batch_backup)
    pc.sh, pc.batch_close = sh_backup, batch_close_backup
    for state_file, contents in state_backups.items():
        if contents is None:
            state_file.unlink(missing_ok=True)
        else:
            state_file.write_bytes(contents)

diagnosis = diagnosis_for(jobs())
assert diagnosis["run_id"] == RUN_ID and diagnosis["run_attempt"] == 1
assert diagnosis["jobs"] == [{"name": "ci/agent-shell-sandbox-macos", "runner_id": 0, "labels": ["macos-15"]}]
assert "runner_id=0" in pc.batch_runner_reason(diagnosis)
assert "labels=macos-15" in pc.batch_runner_reason(diagnosis)
assert "no steps ran" in pc.batch_runner_reason(diagnosis)
assert "no test job reported a failure" in pc.batch_runner_reason(diagnosis)

# A separate cancelled job that did run steps is still incomplete, not a recorded test failure.
sibling_jobs = jobs()
sibling_jobs.append({"id": 151865886697, "name": "ci/tests (heavy a)", "conclusion": "cancelled",
                     "runner_id": 1004, "runner_name": "GitHub Actions 1004", "labels": ["ubuntu-latest"],
                     "steps": [{"name": "Run tests", "conclusion": "success"}]})
sibling = diagnosis_for(sibling_jobs)
assert sibling["jobs"] == [{"name": "ci/agent-shell-sandbox-macos", "runner_id": 0, "labels": ["macos-15"]}]
assert {job["name"] for job in sibling["underlying"]} >= {"ci/tests (heavy a)"}
sibling_reason = pc.batch_runner_reason(sibling)
assert "other non-aggregate jobs were unfinished (ci/tests (heavy a)=cancelled)" in sibling_reason, sibling_reason

# An actual child-job failure, or a failure in a non-aggregate step, remains a real CI finding.
assert diagnosis_for(jobs(real_failure=True)) is None
assert diagnosis_for(jobs(bad_aggregate_step=True)) is None
assert diagnosis_for(jobs(unavailable=False)) is None
assert pc.batch_runner_diagnosis(["ci/tests", "ci/standards-check"], ROLLUP) is None

# A failed child on a later Actions jobs page must not be hidden by the runner diagnosis.
first_page = jobs()
first_page.extend({"name": f"ci/tests (shard {n})", "conclusion": "success", "steps": []} for n in range(98))
later_page = [{"name": "ci/tests (shard 100)", "conclusion": "failure", "steps": [{"name": "Run tests", "conclusion": "failure"}]}]
def paginated_jobs(*args):
    if args[1].endswith("/jobs?per_page=100") or args[1].endswith("/jobs?per_page=100&page=1"):
        return {"total_count": 101, "jobs": first_page[:100]}
    if args[1].endswith("/jobs?per_page=100&page=2"):
        return {"total_count": 101, "jobs": later_page}
    if args[1].endswith(f"/actions/runs/{RUN_ID}"):
        return {"run_attempt": 1, "status": "completed"}
    raise AssertionError(args)
pc.gh_json = paginated_jobs
assert pc.batch_runner_diagnosis(["ci/tests"], ROLLUP) is None, \
    "a failed child test job on a later page must preserve normal fixer routing"

# A real test-job failure bypasses the runner diagnosis and keeps the existing fixer route.
pc.gh_json = batch_api
current_jobs[0] = jobs(real_failure=True)
batch_red_calls = []
pc.batch_red = lambda b, bad, rollup, live, rows: batch_red_calls.append(bad)
second_batch = dict(batch, pr=901, runner_retry=None)
view["headRefOid"] = second_batch["commit"]
pc.batch_open_step(second_batch, {1: "c" * 40, 2: "d" * 40},
                   {1: {"gate_head": "c" * 40}, 2: {"gate_head": "d" * 40}}, rows, {}, set())
assert batch_red_calls == [["ci/tests"]], batch_red_calls

# A stale aggregate stays parked while the rerun has not advanced; the second completed attempt rests both members.
pc.gh_json = lambda *args: {"status": "in_progress", "run_attempt": 2}
pending = pc.batch_runner_retry_pending(saved, ["ci/tests"], ROLLUP, rows)
assert pending is saved and rows == []
pc.gh_json = lambda *args: {"status": "completed", "run_attempt": 2}
assert pc.batch_runner_retry_pending(saved, ["ci/tests"], ROLLUP, rows) is None
closed = []
state_updates = []
pc.batch_close = lambda b, why: (closed.append(why), True)[1]
pc.set_state = lambda pr, **fields: state_updates.append((pr, fields))
pc.die = lambda pr, status, why: {"status": status, "why": why}
second = dict(diagnosis, run_attempt=2, run_status="completed")
after = pc.batch_retry_runner(saved, second, rows)
assert after["pr"] is None
assert [pr for pr, state in rows] == [1, 2]
assert all(state["status"] == "RESTING" for _, state in rows)
assert "rerun attempt 2" in closed[0] and "no test job reported a failure" in closed[0]

# Auth stderr is classified without copying its contents or token into the returned reason or ledger.
pc.ledger = real_ledger
pc.LEDGER.write_text("")
vp = WORK / "findings.md"
vp.write_text("FAIL\nno source change\n")
stale_dir = WORK / "prs" / "397" / "esc-3-dispute"
stale_dir.mkdir(parents=True)
(stale_dir / "decision.md").write_text("CONTINUE\nstale decision\n")
secret = "sk-ant-api03-DO-NOT-LEAK"

def auth_failure(role, model, brief, cwd, outdir, pr):
    assert not (outdir / "decision.md").exists(), "old decision must not survive into a retry"
    (outdir / "err.txt").write_text(f"API Error 401 authentication_error: invalid bearer token {secret}\n")
    return {"rc": 1}

pc.ESCALATE_MODEL = "opus"  # the configured runner maps to Claude CLI
pc.run_agent = auth_failure
result = pc.escalate(397, 3, 4, dispute=(vp, "local checks passed"))
assert result == ("ESCALATE", "Claude CLI authentication failed; run `claude auth login` on the chain host, then retry")
assert secret not in result[1] and secret not in pc.LEDGER.read_text()
error_row = json.loads(pc.LEDGER.read_text().splitlines()[-1])
assert error_row["decision"] == "ERROR" and error_row["rc"] == 1 and "authentication" in error_row["reason"]

# A stale authentication error from a prior escalation is not attributed to a retry with no new logs.
pc.ESCALATE_MODEL = "codex:gpt-6.1-terra"
stale_log_dir = WORK / "prs" / "398" / "esc-1"
stale_log_dir.mkdir(parents=True)
(stale_log_dir / "err.txt").write_text("401 unauthorized: token expired\n")
pc.run_agent = lambda *args: {"rc": 17}
result = pc.escalate(398, 1, 2)
assert result == ("ESCALATE", "the escalation agent exited with code 17 without writing a decision.md")
assert "FileNotFoundError" not in result[1]

# Fresh Codex authentication errors include the configured CLI's login command.
codex_auth_dir = WORK / "prs" / "401" / "esc-1"
codex_auth_dir.mkdir(parents=True)
(codex_auth_dir / "err.txt").write_text("401 unauthorized: login required")
codex_reason = pc.escalation_failure_reason(codex_auth_dir, "codex:gpt-6.1-terra", res={"rc": 1})
assert "codex login" in codex_reason, codex_reason

# A successful process that omitted its decision still reports its exit status.
pc.run_agent = lambda *args: {"rc": 0}
result = pc.escalate(399, 1, 2)
assert result == ("ESCALATE", "the escalation agent exited with code 0 without writing a decision.md")

# The bounded diagnostic read must still recognize an auth error before a long CLI log tail.
long_log_dir = WORK / "prs" / "400" / "esc-1"
long_log_dir.mkdir(parents=True)
(long_log_dir / "err.txt").write_text("401 unauthorized: authentication required\n" + "x" * 13000)
long_reason = pc.escalation_failure_reason(long_log_dir, "opus", res={"rc": 1})
assert "claude auth login" in long_reason, long_reason

print("PASS: runnerless aggregate retry/rest and escalation auth diagnostics")
