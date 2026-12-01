"""Stop must find double-forked children adopted by the chain owner."""
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_stop_kills_double_forked_descendant(tmp_path, monkeypatch):
    if sys.platform != "linux":
        return
    monkeypatch.setenv("PR_CHAIN_CONFIG", str(ROOT / "chain/tests/test-config.toml"))
    monkeypatch.setenv("KIT_WORK", str(tmp_path))
    loader = importlib.machinery.SourceFileLoader("board_double_fork", str(ROOT / "bin/pr-chain-board"))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_double_fork", loader))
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
        f"open({str(agent_file)!r},'w').write(str(agent.pid)); time.sleep(30)"
    )
    owner = subprocess.Popen([sys.executable, "-c", owner_code])
    try:
        deadline = time.monotonic() + 3
        while (
            not agent_file.exists()
            or not agent_file.read_text().strip()
            or not daemon_file.exists()
            or not daemon_file.read_text().strip()
        ):
            if time.monotonic() >= deadline:
                raise AssertionError("owner did not start agent and double-forked child")
            time.sleep(0.01)
        agent_pid = int(agent_file.read_text())
        daemon_pid = int(daemon_file.read_text())
        (lock / "pid").write_text(str(owner.pid))
        (lock / "agent-pid").write_text(str(agent_pid))
        (lock / "agent-pgid").write_text(str(agent_pid))
        (lock / "subreaper").write_text(str(owner.pid))

        board._stop_locked_run(1580, lock, "reviewer", "board-stop")
        owner.wait(timeout=2)
        state = subprocess.run(
            ["/bin/ps", "-o", "stat=", "-p", str(daemon_pid)], capture_output=True, text=True, check=False
        ).stdout.strip()
        assert not state or state.startswith("Z"), f"double-fork child {daemon_pid} survived in state {state}"
        assert not lock.exists(), "Stop did not remove the lock"
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait()
        try:
            os.kill(int(daemon_file.read_text()), signal.SIGKILL)
        except (OSError, ValueError):
            pass
        shutil.rmtree(tmp_path, ignore_errors=True)
