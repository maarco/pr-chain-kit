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

    def test_git_gets_slow_transfer_guard_without_overriding_an_existing_value(self) -> None:
        echo_git = Path(self.store.repo_path).parent / "echo-bin" / "git"
        echo_git.parent.mkdir()
        echo_git.write_text("#!/bin/sh\necho \"$GIT_HTTP_LOW_SPEED_LIMIT $GIT_HTTP_LOW_SPEED_TIME\"\n", encoding="utf-8")
        echo_git.chmod(0o755)
        path = f"{echo_git.parent}{os.pathsep}{os.environ['PATH']}"
        with mock.patch.dict(os.environ, {"PATH": path, "GIT_HTTP_LOW_SPEED_TIME": "5"}):
            os.environ.pop("GIT_HTTP_LOW_SPEED_LIMIT", None)
            result = self.store._git("fetch", "origin")
        self.assertEqual(result.stdout.strip(), "1000 5")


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


class TimedOutOutcomeTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        subprocess.run(["git", "init", "--quiet", str(self.root / "repo")], check=True)
        self.store = GitPushRefStore(self.root / "repo")

    def test_timed_out_push_is_an_unknown_outcome_not_a_lost_race(self) -> None:
        # The killed push may still land, so a third value on origin proves nothing about this write.
        ref = f"{shared_authority.CLAIM_REF_PREFIX}/pr-1"
        old, new, other = "a" * 40, "b" * 40, "c" * 40
        timed_out = subprocess.CompletedProcess([], 124, "", "git push timed out after 60s")
        with mock.patch.object(self.store, "_git", return_value=timed_out), \
                mock.patch.object(self.store, "read_ref", return_value=other), \
                self.assertRaises(shared_authority.UnknownRefOutcome):
            self.store.compare_and_swap({ref: (old, new)})

    def test_timed_out_object_check_is_an_error_not_a_missing_object(self) -> None:
        timed_out = subprocess.CompletedProcess([], 124, "", "git cat-file timed out after 60s")
        with mock.patch.object(self.store, "_git", return_value=timed_out), \
                self.assertRaisesRegex(RefStoreError, "timed out"):
            self.store._has_object("a" * 40)

    def test_timeout_also_kills_the_transport_child(self) -> None:
        pidfile = self.root / "child.pid"
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        fake_git = fake_bin / "git"
        fake_git.write_text(f"#!/bin/sh\nsleep 30 &\necho $! > {pidfile}\nwait\n", encoding="utf-8")
        fake_git.chmod(0o755)
        with mock.patch.object(shared_authority, "GIT_TIMEOUT_SECONDS", 1), \
                mock.patch.dict(os.environ, {"PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}"}):
            self.store._git("push", "origin", check=False)
        child = int(pidfile.read_text())
        for _ in range(50):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        os.kill(child, 9)
        self.fail("the transport child outlived the timed-out git call")


if __name__ == "__main__":
    unittest.main()
