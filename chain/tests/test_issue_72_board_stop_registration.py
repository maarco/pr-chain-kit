"""Stop handles the interval after agent PID registration and before PGID registration."""
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="stop-registration-work--"))
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board_registration", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_registration", loader))
loader.exec_module(board)
board.WORK = WORK
lock = WORK / "locks/1580"
lock.mkdir(parents=True)
(lock / "pid").write_text("999999999")
agent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
try:
    # start_new_session gives the child a process group equal to its PID.
    (lock / "agent-pid").write_text(str(agent.pid))
    board._kill_pid = lambda _pid: None
    board._stop_locked_run(1580, lock, "maintainer", "board-stop")
    agent.wait(timeout=1)
    assert not lock.exists()
finally:
    if agent.poll() is None:
        os.killpg(agent.pid, signal.SIGKILL)
        agent.wait()
    shutil.rmtree(WORK, ignore_errors=True)
print("agent stopped during PID registration")
