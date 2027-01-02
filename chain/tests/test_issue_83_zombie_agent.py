import os
import pathlib
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import recovery


def test_exited_zombie_agent_is_not_live():
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    try:
        for _ in range(12000):
            state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False).stdout.strip()
            if state.startswith("Z"):
                break
            time.sleep(0.01)
        assert state.startswith("Z")
        record = {"instance_id": recovery.instance_id(), "agent_session": {"pid": pid, "start": recovery.process_start(pid)}}
        assert recovery.process_alive(record) is False
    finally:
        os.waitpid(pid, 0)
