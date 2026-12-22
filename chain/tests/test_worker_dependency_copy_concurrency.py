"""Concurrent host workers must not remove a dependency copy while it starts."""

import fcntl
import os
import subprocess
import threading
from pathlib import Path

import chain.shared_worker as shared_worker
from chain.shared_worker import isolated_command


def git(path: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


def test_concurrent_workers_keep_a_copy_until_its_lock_is_held(tmp_path, monkeypatch):
    workspace = tmp_path / "worktree"
    frontend = workspace / "web" / "frontend"
    frontend.mkdir(parents=True)
    output = tmp_path / "output"
    output.mkdir()
    (frontend / "package.json").write_text('{"name":"web"}\n')
    (workspace / ".gitignore").write_text("node_modules/\n")
    git(workspace, "init", "-q", "-b", "main")
    git(workspace, "config", "user.name", "worker test")
    git(workspace, "config", "user.email", "worker-test@example.invalid")
    git(workspace, "add", "-A")
    git(workspace, "commit", "-q", "-m", "base")
    installed = tmp_path / "cache" / "node_modules"
    installed.mkdir(parents=True)
    (installed / "tool.js").write_text("module.exports = 'works'\n")
    (frontend / "node_modules").symlink_to(installed, target_is_directory=True)
    copies = tmp_path / "copies"

    def worker():
        return isolated_command(
            ("true",), workspace, {"PATH": os.environ["PATH"]}, writable_paths=(output,),
            workspace_writable=True, backend="host", dependency_dir="web/frontend/node_modules",
            dependency_copies=copies,
        )

    real_flock = shared_worker.fcntl.flock
    first_opened = threading.Event()
    release_first = threading.Event()
    sweeper_has_lock = threading.Event()
    release_sweeper = threading.Event()
    results, errors = [], []
    paused_once = False

    def controlled_flock(handle, operation):
        nonlocal paused_once
        descriptor = handle.fileno() if hasattr(handle, "fileno") else handle
        path = os.readlink(f"/proc/self/fd/{descriptor}")
        if operation == fcntl.LOCK_EX and path.endswith("/lock") and not paused_once:
            paused_once = True
            first_opened.set()
            assert release_first.wait(10)
        if operation == (fcntl.LOCK_EX | fcntl.LOCK_NB) and path.endswith("/lock"):
            real_flock(handle, operation)
            sweeper_has_lock.set()
            assert release_sweeper.wait(10)
            return
        return real_flock(handle, operation)

    monkeypatch.setattr(shared_worker.fcntl, "flock", controlled_flock)

    def start_worker():
        try:
            results.append(worker())
        except BaseException as exc:
            errors.append(exc)

    first = threading.Thread(target=start_worker)
    second = None
    first.start()
    try:
        assert first_opened.wait(10)
        second = threading.Thread(target=start_worker)
        second.start()
        if sweeper_has_lock.wait(2):
            release_sweeper.set()
            second.join(10)
        release_first.set()
        first.join(10)
        if second:
            second.join(10)
        assert not errors, f"concurrent worker startup failed: {errors!r}"
        assert len(results) == 2
    finally:
        release_sweeper.set()
        release_first.set()
        first.join(10)
        if second:
            second.join(10)
        for sandbox in results:
            sandbox.close()
