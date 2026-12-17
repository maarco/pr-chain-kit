"""A new board run has no transcript until its agent writes the first output."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib
import subprocess
import tempfile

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
(WORK / "claims" / "123").mkdir(parents=True)
(WORK / "claims" / "123" / "pid").write_text("1234")
run = WORK / "prs" / "123" / "r1-review"
run.mkdir(parents=True)
(run / "brief.md").write_text("review prompt")

state = board.state()
assert state["current"]["agent"]["dir"] == "r1-review", state
assert state["current"]["agent"]["events"] == [], state["current"]["agent"]
assert "No agent output yet." in board.PAGE
print("PASS")
