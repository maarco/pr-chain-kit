"""Stop waits for an in-progress agent process registration."""
import fcntl
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="registration-lock-work--"))
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board_registration_lock", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_registration_lock", loader))
loader.exec_module(board)
board.WORK = WORK
lock = WORK / "locks/1580"
lock.mkdir(parents=True)
owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
agent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
(lock / "pid").write_text(str(owner.pid))
registration = (lock / "registration.lock").open("w")
fcntl.flock(registration, fcntl.LOCK_EX)
stopper = threading.Thread(target=board._stop_locked_run, args=(1580, lock, "maintainer", "board-stop"))
try:
    stopper.start()
    time.sleep(.1)
    assert stopper.is_alive(), "stop did not wait for registration to finish"
    (lock / "agent-pid").write_text(str(agent.pid))
    (lock / "agent-pgid").write_text(str(agent.pid))
    fcntl.flock(registration, fcntl.LOCK_UN)
    registration.close()
    stopper.join(timeout=2)
    assert not stopper.is_alive(), "stop did not finish after registration"
    agent.wait(timeout=1)
    assert not lock.exists()
finally:
    if not registration.closed:
        fcntl.flock(registration, fcntl.LOCK_UN)
        registration.close()
    for proc in (agent, owner):
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    shutil.rmtree(WORK, ignore_errors=True)
print("stop waited for registered process group")
