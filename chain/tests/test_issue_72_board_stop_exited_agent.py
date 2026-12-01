"""Stop must kill subreaper-owned descendants after the agent exits."""
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_stop_kills_detached_descendant_after_agent_exit(tmp_path, monkeypatch):
    if sys.platform != "linux":
        pytest.skip("the chain uses a Linux subreaper for escaped descendants")
    monkeypatch.setenv("PR_CHAIN_CONFIG", str(ROOT / "chain/tests/test-config.toml"))
    monkeypatch.setenv("KIT_WORK", str(tmp_path))
    loader = importlib.machinery.SourceFileLoader("board_exited_agent", str(ROOT / "bin/pr-chain-board"))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_exited_agent", loader))
    loader.exec_module(board)
    board.WORK = tmp_path
    lock = tmp_path / "locks/1580"
    lock.mkdir(parents=True)
    daemon_file = tmp_path / "daemon.pid"
    agent_file = tmp_path / "agent.pid"
    daemon_code = (
        "import os,sys,time; first=os.fork(); os._exit(0) if first else None; os.setsid(); "
        "second=os.fork(); os._exit(0) if second else None; "
        "open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(30)"
    )
    owner_code = (
        "import ctypes,os,subprocess,sys,time; ctypes.CDLL(None).prctl(36,1,0,0,0); "
        f"agent=subprocess.Popen([sys.executable,'-c',{daemon_code!r},{str(daemon_file)!r}],start_new_session=True); "
        f"open({str(agent_file)!r},'w').write(str(agent.pid)); agent.wait(); time.sleep(30)"
    )
    owner = subprocess.Popen([sys.executable, "-c", owner_code])
    try:
        deadline = time.monotonic() + 3
        while (not daemon_file.exists() or not daemon_file.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert daemon_file.exists() and daemon_file.read_text().strip(), "agent did not start its detached daemon"
        agent_pid = int(agent_file.read_text())
        daemon_pid = int(daemon_file.read_text())
        (lock / "pid").write_text(str(owner.pid))
        (lock / "agent-pid").write_text(str(agent_pid))
        (lock / "agent-pgid").write_text(str(agent_pid))
        (lock / "subreaper").write_text(str(owner.pid))

        board._stop_locked_run(1580, lock, "reviewer", "board-stop")
        state = subprocess.run(
            ["/bin/ps", "-o", "stat=", "-p", str(daemon_pid)], capture_output=True, text=True, check=False
        ).stdout.strip()
        assert not state or state.startswith("Z"), f"detached daemon {daemon_pid} survived in state {state}"
        assert not lock.exists(), "Stop did not remove the lock"
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait()
        if daemon_file.exists() and daemon_file.read_text().strip():
            try:
                os.kill(int(daemon_file.read_text()), signal.SIGKILL)
            except (OSError, ValueError):
                pass
        shutil.rmtree(tmp_path, ignore_errors=True)
