"""A new board run has no transcript until its agent writes the first output."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="board-no-output--"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board", str(ROOT / "bin/pr-chain-board"))
spec = importlib.util.spec_from_loader("board", loader)
board = importlib.util.module_from_spec(spec)
loader.exec_module(board)
board.WORK = WORK
board.refresh_pick = lambda: None
board.ledger_rows = list
board.spend = lambda *args: {"today": 0, "today_usd": 0, "today_runs": 0, "today_missing": 0,
                             "by_end": {}, "by_end_usd": {}, "cur": 0, "cur_usd": 0, "cur_runs": []}
board.alive = lambda pid: True
board.subprocess.run = lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 1, stdout="")
def unavailable_cwds(*_args, **_kwargs):
    raise RuntimeError("process working folders unavailable")

board.procs.proc_cwds = unavailable_cwds

(WORK / "logs").mkdir(parents=True)
(WORK / "active-runs").mkdir(parents=True)
board.shared_activity.process_start = lambda pid: "start-123"  # the record must match the process start time
run_log = WORK / "logs" / "run-123.log"
previous_line = "[00:00:00] #123 previous run output that belongs only to the previous invocation"
run_log.write_text(previous_line + "\n")
log_offset = run_log.stat().st_size
started = time.time()
generation = "current-run"
(WORK / "active-runs" / "123.json").write_text(json.dumps({
    "kind": "pr", "number": 123, "started": started, "node": "review", "generation": generation,
    "log_offset": log_offset,
    "host": board.shared_activity.host_session(), "pid": os.getpid(), "process_start": "start-123",
}))
run = WORK / "prs" / "123" / "r1-review"
run.mkdir(parents=True)
(run / "brief.md").write_text("review prompt")
(run / ".shared-run").write_text(generation)
os.utime(run, (started - 0.005, started - 0.005))
current_line = "[00:00:00] #123 review started"
with run_log.open("a") as log:
    log.write(current_line + "\n")
os.utime(run_log, (started - 0.005, started - 0.005))
assert run.stat().st_mtime < started
assert run_log.stat().st_mtime < started

state = board.state()
assert state["current"]["agent"]["dir"] == "r1-review", state
assert previous_line not in state["log"], state["log"]
assert state["log"] == [current_line]
assert state["current"]["agent"]["events"] == [], state["current"]["agent"]
assert "No agent output yet." in board.PAGE

# A prior stage remains on disk while the shared run has advanced to review.
run.rename(run.with_name(run.name + ".old"))
old_stage = WORK / "prs" / "123" / "r1-fix"
old_stage.mkdir()
(old_stage / "brief.md").write_text("previous stage")
os.utime(old_stage, (started - 0.005, started - 0.005))
state = board.state()
assert state["current"]["agent"]["dir"] == "", state

# A retained directory with the current role still belongs to the prior run.
stale_same_role = WORK / "prs" / "123" / "r1-review"
stale_same_role.mkdir()
(stale_same_role / "brief.md").write_text("previous review round")
(stale_same_role / ".shared-run").write_text("previous-run")
os.utime(stale_same_role, (started - 0.005, started - 0.005))
state = board.state()
assert state["current"]["agent"]["dir"] == "", state
print("PASS")
