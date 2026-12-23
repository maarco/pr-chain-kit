"""Dead worker roots are reclaimed without disturbing live workers."""
from __future__ import annotations

import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chain.shared_worker import (  # noqa: E402
    isolated_command,
)


class DeadWorkerFoldersTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="issue-659-test-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.workspace = self.base / "workspace"
        self.workspace.mkdir()
        self.tmp = self.base / "tmp"
        self.tmp.mkdir()
        self.patch = patch.object(tempfile, "tempdir", str(self.tmp))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def worker(self):
        return isolated_command(["true"], self.workspace, backend="host")

    def test_00_killed_controller_root_is_removed(self):
        code = ("import sys; from chain.shared_worker import isolated_command; "
                "w = isolated_command(['true'], sys.argv[1], backend='host'); "
                "print(w.root, flush=True); sys.stdin.read()")
        process = subprocess.Popen([sys.executable, "-B", "-c", code, str(self.workspace)],
                                   cwd=ROOT, env={**os.environ, "TMPDIR": str(self.tmp)},
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        self.addCleanup(process.stdin.close)
        self.addCleanup(process.stdout.close)
        root = Path(process.stdout.readline().strip())
        self.assertTrue(root.is_dir())
        process.send_signal(signal.SIGKILL)
        process.wait(timeout=10)
        self.assertTrue(root.is_dir())
        with self.worker():
            self.assertFalse(root.exists())

    def test_agent_that_outlives_its_controller_keeps_both_folders(self):
        from chain.shared_worker import _sweep_dead_workers

        (self.workspace / ".gitignore").write_text("modules/\n", encoding="utf-8")
        for args in (["init", "-q"], ["add", ".gitignore"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "base"]):
            subprocess.run(["git", "-C", str(self.workspace), *args], check=True)
        installed = self.workspace / "modules"
        installed.mkdir()
        (installed / "package").write_text("x", encoding="utf-8")
        copies = self.base / "copies"
        code = ("import subprocess, sys; from chain.shared_worker import isolated_command; "
                "w = isolated_command(['true'], sys.argv[1], backend='host', dependency_dir='modules', dependency_copies=sys.argv[2]); "
                "agent = subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.read()'], stdout=subprocess.DEVNULL, pass_fds=w.pass_fds); "
                "print(w.root, w.dependency_copy[0], flush=True); agent.wait()")
        process = subprocess.Popen([sys.executable, "-B", "-c", code, str(self.workspace), str(copies)],
                                   cwd=ROOT, env={**os.environ, "TMPDIR": str(self.tmp)},
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stderr.close)
        self.addCleanup(lambda: process.stdin.closed or process.stdin.close())
        folders = [Path(p) for p in process.stdout.readline().split()]
        self.assertEqual(len(folders), 2)
        process.kill()
        process.wait(timeout=10)
        for parent in (self.tmp, copies):
            _sweep_dead_workers(parent)
        self.assertEqual([f.is_dir() for f in folders], [True, True])
        process.stdin.close()  # the agent ends
        process.stderr.read()  # its copy of the pipe closes when it is gone
        for parent in (self.tmp, copies):
            _sweep_dead_workers(parent)
        self.assertEqual([f.exists() for f in folders], [False, False])

    def test_live_root_survives(self):
        with self.worker() as live:
            with self.worker():
                self.assertTrue(live.root.is_dir())

    def test_folder_held_only_by_the_supervisor_survives(self):
        from chain.shared_worker import _container_supervisor, _hold_folder, _sweep_dead_workers

        root = self.tmp / "pr-chain-worker-orphan"
        root.mkdir()
        _hold_folder(root).close()  # the controller is gone
        spec = self.base / "spec.json"
        spec.write_text(json.dumps({"sandbox_root": str(root)}), encoding="utf-8")
        seen = []

        def next_worker(_fd, _operation, real=fcntl.flock):
            real(_fd, _operation)
            if not seen and _operation & fcntl.LOCK_SH and _operation & fcntl.LOCK_NB:
                seen.append(True)
                _sweep_dead_workers(self.tmp)
                self.assertTrue(root.is_dir())

        with patch.object(fcntl, "flock", next_worker), self.assertRaises(KeyError):
            _container_supervisor(spec)  # stops at the first missing field, after it took the lock
        self.assertTrue(seen)
        _sweep_dead_workers(self.tmp)
        self.assertFalse(root.exists())

    def test_legacy_age_uses_newest_top_level_change(self):
        old = self.tmp / "pr-chain-worker-old"
        fresh = self.tmp / "pr-chain-worker-fresh"
        recent_child = self.tmp / "pr-chain-worker-recent-child"
        for path in (old, fresh, recent_child):
            path.mkdir()
        child = recent_child / "output"
        child.write_text("in use", encoding="utf-8")
        past = time.time() - 25 * 60 * 60
        os.utime(old, (past, past))
        os.utime(recent_child, (past, past))
        with self.worker():
            self.assertFalse(old.exists())
            self.assertTrue(fresh.is_dir())
            self.assertTrue(recent_child.is_dir())

    def test_link_is_not_followed(self):
        target = self.base / "target"
        target.mkdir()
        (target / "keep").write_text("keep", encoding="utf-8")
        link = self.tmp / "pr-chain-worker-link"
        link.symlink_to(target, target_is_directory=True)
        with self.worker():
            self.assertTrue(link.is_symlink())
            self.assertTrue((target / "keep").is_file())

    def test_recent_nested_legacy_write_keeps_root(self):
        root = self.tmp / "pr-chain-worker-legacy"
        output = root / "workspace" / "results.txt"
        output.parent.mkdir(parents=True)
        output.write_text("started", encoding="utf-8")
        old = time.time() - 25 * 60 * 60
        os.utime(root, (old, old))
        os.utime(output.parent, (old, old))
        output.write_text("worker still running", encoding="utf-8")
        with self.worker():
            self.assertTrue(root.is_dir(), "recent worker output was deleted with its no-lock root")

    def test_active_legacy_root_survives(self):
        from chain.shared_worker import _sweep_dead_workers

        root = self.tmp / "pr-chain-worker-active-legacy"
        work = root / "workspace"
        work.mkdir(parents=True)
        (work / "input").write_text("worker data", encoding="utf-8")
        old = time.time() - 25 * 60 * 60
        for path in (root, work, work / "input"):
            os.utime(path, (old, old))
        worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], cwd=work)

        def stop_worker():
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=10)

        self.addCleanup(stop_worker)
        _sweep_dead_workers(self.tmp)
        self.assertIsNone(worker.poll())
        self.assertTrue(root.is_dir(), "an active legacy worker lost its idle root")


if __name__ == "__main__":
    unittest.main()
