"""Stop must catch detached descendants spawned during agent shutdown."""
import importlib.machinery
import importlib.util
import os
import pathlib
import signal
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_sigterm_spawned_detached_child_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setenv("PR_CHAIN_CONFIG", str(ROOT / "chain/tests/test-config.toml"))
    monkeypatch.setenv("KIT_WORK", str(tmp_path))
    loader = importlib.machinery.SourceFileLoader("board_spawn_on_signal", str(ROOT / "bin/pr-chain-board"))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_spawn_on_signal", loader))
    loader.exec_module(board)
    board.WORK = tmp_path
    lock = tmp_path / "locks/1580"
    lock.mkdir(parents=True)
    (lock / "pid").write_text("999999999")
    child_file = tmp_path / "child.pid"
    ready_file = tmp_path / "ready"
    agent_code = (
        "import signal, subprocess, sys, time; "
        "f=sys.argv[1]; ready=sys.argv[2]; "
        "h=lambda *_: open(f,'w').write(str(subprocess.Popen(" 
        "[sys.executable,'-c','import time; time.sleep(30)'],start_new_session=True).pid)); "
        "signal.signal(signal.SIGTERM,h); open(ready,'w').write('ready'); time.sleep(30)"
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
        child_pid = int(child_file.read_text())
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            stat = pathlib.Path(f"/proc/{child_pid}/stat")
            if not stat.exists() or stat.read_text().split()[2] == "Z":
                break
            time.sleep(0.01)
        else:
            state = pathlib.Path(f"/proc/{child_pid}/stat").read_text().split()[2]
            raise AssertionError(f"detached child {child_pid} survived Stop in state {state}")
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
