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
        assert not child_file.exists(), "Stop ran the agent's SIGTERM handler before termination"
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
