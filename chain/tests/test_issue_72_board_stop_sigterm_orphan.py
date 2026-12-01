"""Stop must not let a signal handler orphan a detached child."""
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="stop-sigterm-orphan-work--"))
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board_sigterm_orphan", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_sigterm_orphan", loader))
loader.exec_module(board)
board.WORK = WORK
lock = WORK / "locks/1580"
lock.mkdir(parents=True)
(lock / "pid").write_text("999999999")
child_file = WORK / "child.pid"
ready_file = WORK / "ready"
agent_code = (
    "import os,signal,subprocess,sys,time; "
    "signal.signal(signal.SIGTERM,lambda *_:(open(sys.argv[1],'w').write(str(subprocess.Popen(" 
    "[sys.executable,'-c','import time; time.sleep(30)'],start_new_session=True).pid)),os._exit(0))); "
    "open(sys.argv[2],'w').write('ready'); time.sleep(30)"
)
agent = subprocess.Popen(
    [sys.executable, "-c", agent_code, str(child_file), str(ready_file)], start_new_session=True
)
(lock / "agent-pid").write_text(str(agent.pid))
(lock / "agent-pgid").write_text(str(agent.pid))
try:
    deadline = time.monotonic() + 3
    while not ready_file.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ready_file.exists(), "agent did not install its SIGTERM handler"

    board._stop_locked_run(1580, lock, "reviewer", "board-stop")
    agent.wait(timeout=2)
    if child_file.exists():
        child_pid = int(child_file.read_text())
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            pass
        else:
            raise AssertionError(f"detached child {child_pid} survived Stop")
    assert not lock.exists(), "Stop did not remove the lock"
finally:
    if child_file.exists():
        try:
            os.kill(int(child_file.read_text()), signal.SIGKILL)
        except ProcessLookupError:
            pass
    if agent.poll() is None:
        agent.kill()
        agent.wait()
    shutil.rmtree(WORK, ignore_errors=True)
print("Stop did not leave a detached child")
