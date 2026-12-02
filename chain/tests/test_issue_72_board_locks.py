"""Board lock status exposes liveness without process IDs or filesystem writes."""

import importlib.machinery
import importlib.util
import os
import pathlib
import tempfile
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_lock_status():
    with tempfile.TemporaryDirectory(prefix="lockswork--") as work:
        env = {"PR_CHAIN_CONFIG": str(ROOT / "chain/tests/test-config.toml"), "KIT_WORK": work}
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

        with mock.patch.object(board.os, "kill", side_effect=PermissionError):
            (lock / "pid").write_text(str(os.getpid()))
            assert board.lock_info(1580) == {"locked": True}

        read_fd, write_fd = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(read_fd)
            os._exit(0)
        os.close(write_fd)
        try:
            assert os.read(read_fd, 1) == b""
            (lock / "pid").write_text(str(pid))
            assert board.lock_info(1580) == {"locked": False}
            assert board.alive(pid) is False
            assert board.procs.pid_alive(pid) is False
        finally:
            os.close(read_fd)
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


if __name__ == "__main__":
    test_lock_status()
    test_lock_status_without_waitid()
    print("board lock status: PASS")
