"""Board lock status exposes liveness without process IDs or filesystem writes."""

import importlib.machinery
import importlib.util
import os
import pathlib
import signal
import tempfile
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_lock_status():
    with tempfile.TemporaryDirectory(prefix="lockswork--") as work:
        env = {"PR_CHAIN_CONFIG": str(ROOT / "chain/tests/test-config/config.json"), "KIT_WORK": work}
        with mock.patch.dict(os.environ, env):
            loader = importlib.machinery.SourceFileLoader("board_locks", str(ROOT / "bin/pr-chain-board"))
            board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
            loader.exec_module(board)
        board.WORK = pathlib.Path(work)
        assert board.lock_info(1580) == {"locked": False}

        lock = board.WORK / "locks/1580"
        lock.mkdir(parents=True)
        (lock / "pid").write_text(str(os.getpid()))
        assert board.lock_info(1580) == {"locked": True}
        assert sorted(p.name for p in lock.iterdir()) == ["pid"]

        (lock / "pid").write_text("invalid")
        assert board.lock_info(1580) == {"locked": False}
        assert (lock / "pid").read_text() == "invalid"

        (lock / "pid").write_text("١")
        assert board.lock_info(1580) == {"locked": False}

        (lock / "pid").write_bytes(b"\xff")
        assert board.lock_info(1580) == {"locked": False}

        # auto and resume hold the PR claim even though their command lock has a different key.
        claim = board.WORK / "claims/1580"
        claim.mkdir(parents=True)
        (claim / "pid").write_text(str(os.getpid()))
        assert board.lock_info(1580) == {"locked": True}
        (claim / "pid").write_text("0")
        assert board.lock_info(1580) == {"locked": False}
        (claim / "pid").write_text("-1")
        assert board.lock_info(1580) == {"locked": False}
        (claim / "pid").write_text("invalid")
        (lock / "pid").write_text(str(os.getpid()))
        assert board.lock_info(1580) == {"locked": True}

        # A durable hold remains visible even after its owner has exited or its PID was reused.
        (lock / "pid").write_text("invalid")
        (claim / "pid").write_text(str(os.getpid()))
        hold = claim / "control-hold.json"
        hold.write_text(f'{{"pid": {os.getpid()}, "start": -1}}')
        assert board.lock_info(1580) == {"locked": True, "cleanup_required": True}
        assert hold.exists()
        hold.unlink()
        (claim / "pid").unlink()

        with mock.patch.object(board.os, "kill", side_effect=PermissionError):
            (lock / "pid").write_text(str(os.getpid()))
            assert board.lock_info(1580) == {"locked": True}

        # macOS drops a blocked SIGCHLD whose action is the default (ignore), so sigwait
        # would never return there; a no-op handler keeps the signal pending.
        old_handler = signal.signal(signal.SIGCHLD, lambda *_: None)
        old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGCHLD})
        pid = None
        try:
            pid = os.fork()
            if pid == 0:
                os._exit(0)
            signal.sigwait({signal.SIGCHLD})
            (lock / "pid").write_text(str(pid))
            assert board.lock_info(1580) == {"locked": False}
            assert board.alive(pid) is False
            assert board.procs.pid_alive(pid) is False
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
            signal.signal(signal.SIGCHLD, old_handler)
            if pid is not None and pid > 0:
                os.waitpid(pid, 0)


def test_lock_status_without_waitid():
    waitid = getattr(os, "waitid", None)
    try:
        if waitid is not None:
            del os.waitid
        test_lock_status()
    finally:
        if waitid is not None:
            os.waitid = waitid


def test_pid_exit_between_kill_and_ps_is_dead():
    with tempfile.TemporaryDirectory(prefix="lockswork--") as work:
        env = {"PR_CHAIN_CONFIG": str(ROOT / "chain/tests/test-config/config.json"), "KIT_WORK": work}
        with mock.patch.dict(os.environ, env):
            loader = importlib.machinery.SourceFileLoader("board_pid_race", str(ROOT / "bin/pr-chain-board"))
            board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
            loader.exec_module(board)

        with (
            mock.patch.object(board.procs.os, "kill", return_value=None),
            mock.patch.object(board.procs.Path, "read_text", side_effect=OSError("procfs unavailable")),
            mock.patch.object(board.procs.subprocess, "run", return_value=mock.Mock(stdout="", returncode=1)),
        ):
            assert board.procs.pid_alive(12345) is False


if __name__ == "__main__":
    test_lock_status()
    test_lock_status_without_waitid()
    test_pid_exit_between_kill_and_ps_is_dead()
    print("board lock status: PASS")
