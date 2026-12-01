"""Stop must terminate agent descendants that leave the agent process group."""
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="stop-detached-child-work--"))
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board_detached_child", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_detached_child", loader))
loader.exec_module(board)
board.WORK = WORK
lock = WORK / "locks/1580"
lock.mkdir(parents=True)
(lock / "pid").write_text("999999999")
pidfile = WORK / "child.pid"
child_code = "import time; time.sleep(30)"
agent_code = (
    "import pathlib, subprocess, sys, time; "
    "child = subprocess.Popen([sys.executable, '-c', sys.argv[2]], start_new_session=True); "
    "pathlib.Path(sys.argv[1]).write_text(str(child.pid)); time.sleep(30)"
)
agent = subprocess.Popen(
    [sys.executable, "-c", agent_code, str(pidfile), child_code], start_new_session=True
)
try:
    deadline = time.monotonic() + 3
    while not pidfile.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert pidfile.exists(), "agent did not start detached child"
    child_pid = int(pidfile.read_text())
    (lock / "agent-pgid").write_text(str(agent.pid))
    with mock.patch.object(board, "Path", side_effect=OSError("procfs unavailable")):
        board._stop_locked_run(1580, lock, "maintainer", "board-stop")
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.01)
    else:
        raise AssertionError(f"detached child {child_pid} survived after lock removal")
finally:
    if pidfile.exists():
        try:
            os.kill(int(pidfile.read_text()), 9)
        except ProcessLookupError:
            pass
    if agent.poll() is None:
        agent.kill()
        agent.wait()
    shutil.rmtree(WORK, ignore_errors=True)
print("detached agent child stopped")
