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
(WORK / "active-runs" / "123.json").write_text(json.dumps({
    "kind": "pr", "number": 123, "started": time.time(), "node": "review",
    "host": board.shared_activity.host_session(), "pid": os.getpid(), "process_start": "start-123",
}))
run = WORK / "prs" / "123" / "r1-review"
run.mkdir(parents=True)
(run / "brief.md").write_text("review prompt")

# Linux stamps file times from a coarse clock that can lag time.time() by a timer tick, so a folder made right
# after the run record can read a few milliseconds older than the run start (#520).
started = json.loads((WORK / "active-runs" / "123.json").read_text())["started"]
os.utime(run, (started - 0.005, started - 0.005))
state = board.state()
assert state["current"]["agent"]["dir"] == "r1-review", state
assert state["current"]["agent"]["events"] == [], state["current"]["agent"]
assert "No agent output yet." in board.PAGE

# A previous run's folder and log can also be newer than the run start by less than a second.
record_path = WORK / "active-runs" / "123.json"
record = json.loads(record_path.read_text())
record["started"] = time.time()
record_path.write_text(json.dumps(record))
old_mtime = record["started"] - 0.5
os.utime(run, (old_mtime, old_mtime))
run_log = WORK / "logs" / "run-123.log"
run_log.write_text("[previous] #123 old run output\n")
os.utime(run_log, (old_mtime, old_mtime))
state = board.state()
assert state["current"]["agent"]["dir"] == "", state["current"]["agent"]
assert state["log"] == [], state["log"]
print("PASS")
