"""Stop must kill an agent process group that ignores SIGTERM."""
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
WORK = pathlib.Path(tempfile.mkdtemp(prefix="stop-signal-work--"))
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board_stop", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_stop", loader))
loader.exec_module(board)
board.WORK = WORK
lock = WORK / "locks/1580"
lock.mkdir(parents=True)
(lock / "pid").write_text("999999999")
agent = subprocess.Popen(
    [sys.executable, "-c", "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(30)"],
    start_new_session=True, stdout=subprocess.PIPE, text=True,
)
try:
    assert agent.stdout.readline() == "ready\n"
    (lock / "agent-pgid").write_text(str(agent.pid))
    board._stop_locked_run(1580, lock, "maintainer", "board-stop")
    agent.wait(timeout=1)
    assert not lock.exists()
finally:
    if agent.poll() is None:
        os.killpg(agent.pid, signal.SIGKILL)
        agent.wait()
    shutil.rmtree(WORK, ignore_errors=True)
print("SIGTERM-resistant agent stopped")
