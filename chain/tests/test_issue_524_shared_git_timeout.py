"""#524: a shared-state git call that gets no answer from origin times out instead of hanging the worker."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chain import shared_authority
from chain.shared_authority import GitPushRefStore, RefStoreError


class GitHangTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        subprocess.run(["git", "init", "--quiet", str(root / "repo")], check=True)
        self.store = GitPushRefStore(root / "repo")
        # A fake git that hangs like a dead connection. `exec` makes sleep the process the timeout kills.
        fake_bin = root / "bin"
        fake_bin.mkdir()
        fake_git = fake_bin / "git"
        fake_git.write_text("#!/bin/sh\nexec sleep 30\n", encoding="utf-8")
        fake_git.chmod(0o755)
        for patch in (
            mock.patch.object(shared_authority, "GIT_TIMEOUT_SECONDS", 1),
            mock.patch.dict(os.environ, {"PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}"}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_checked_call_raises_refstore_error_when_git_hangs(self) -> None:
        started = time.monotonic()
        with self.assertRaisesRegex(RefStoreError, "timed out after 1s"):
            self.store._git("ls-remote", "--refs", "origin", "refs/heads/main")
        self.assertLess(time.monotonic() - started, 10)

    def test_unchecked_call_returns_nonzero_when_git_hangs(self) -> None:
        started = time.monotonic()
        result = self.store._git("ls-remote", "--refs", "origin", "refs/heads/main", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("timed out", result.stderr)
        self.assertLess(time.monotonic() - started, 10)

    @mock.patch.dict(os.environ, {"GIT_HTTP_LOW_SPEED_TIME": "5"}, clear=True)
    @mock.patch.object(shared_authority.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", ""))
    def test_git_gets_slow_transfer_guard_without_overriding_an_existing_value(self, run: mock.MagicMock) -> None:
        self.store._git("fetch", "origin")
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["env"]["GIT_HTTP_LOW_SPEED_LIMIT"], "1000")
        self.assertEqual(kwargs["env"]["GIT_HTTP_LOW_SPEED_TIME"], "5")
        self.assertEqual(kwargs["timeout"], 1)


class OtherRemoteGitCallsTest(unittest.TestCase):
    def test_merge_flow_and_checkpoint_fetch_abort_stalled_transfers(self) -> None:
        sys.path.insert(0, str(ROOT / "chain"))  # merge_flow imports the chain's github module by bare name
        from chain import merge_flow, shared_checkpoint

        self.assertEqual(merge_flow._ENV["GIT_HTTP_LOW_SPEED_LIMIT"], "1000")
        self.assertEqual(merge_flow._ENV["GIT_HTTP_LOW_SPEED_TIME"], "30")
        # The checkpoint fetch is the one remote call in fetch_checkpoint that bypasses _git.
        source = Path(shared_checkpoint.__file__).read_text()
        fetch = source[source.index("def fetch_checkpoint("):source.index("checkpoint fetch failed")]
        self.assertIn('"GIT_HTTP_LOW_SPEED_LIMIT": "1000"', fetch)


if __name__ == "__main__":
    unittest.main()
