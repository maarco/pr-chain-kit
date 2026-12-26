"""#913: one failed read from GitHub is repeated; a timeout and a push are not."""
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_authority
from shared_authority import GitPushRefStore, RefStoreError, ResourceIdentity, ResourceKind, SharedAuthority

FAULT = "fatal: unable to access 'https://example.test/': Error in the HTTP2 framing layer"


class RepeatFailedReads(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        subprocess.run(["git", "init", "-q", "--bare", str(root / "origin")], check=True, capture_output=True)
        for name in ("writer", "reader"):
            subprocess.run(["git", "clone", "-q", str(root / "origin"), str(root / name)], check=True, capture_output=True)
        writer = SharedAuthority(GitPushRefStore(root / "writer"), verify_delay_seconds=0)
        self.claim = writer.acquire(ResourceIdentity("sample/example", ResourceKind.PR, 41), "host", "run")
        self.ref = self.claim.record.resource.ref
        self.store = GitPushRefStore(root / "reader")
        self.pauses = []
        sleep = mock.patch.object(shared_authority.time, "sleep", side_effect=self.pauses.append)
        sleep.start()
        self.addCleanup(sleep.stop)

    @contextmanager
    def broken(self, command, times, returncode=128, stderr=FAULT):
        """Let the first calls of one git command fail; the rest reach the real repository."""
        real, self.calls = shared_authority.run_git, []

        def run(argv, **kwargs):
            if argv[3] == command:
                self.calls.append(command)
                if len(self.calls) <= times:
                    return subprocess.CompletedProcess(argv, returncode, "", stderr)
            return real(argv, **kwargs)

        with mock.patch.object(shared_authority, "run_git", side_effect=run):
            yield

    def test_a_read_that_fails_once_still_finds_the_claim(self):
        with self.broken("ls-remote", 1):
            self.assertEqual(self.store.read_ref(self.ref), self.claim.oid)

    def test_a_fetch_that_fails_once_still_brings_the_claim(self):
        with self.broken("fetch", 1):
            self.assertEqual(self.store.read_ref(self.ref), self.claim.oid)

    def test_a_lasting_fault_keeps_gits_own_message(self):
        with self.broken("ls-remote", 99), self.assertRaisesRegex(RefStoreError, "HTTP2 framing layer"):
            self.store.read_ref(self.ref)
        self.assertEqual((len(self.calls), len(self.pauses)), (3, 2))

    def test_a_timeout_has_waited_long_enough(self):
        with self.broken("ls-remote", 99, shared_authority.GIT_TIMEOUT_RC, "git ls-remote timed out after 60s"), \
                self.assertRaisesRegex(RefStoreError, "timed out"):
            self.store.read_ref(self.ref)
        self.assertEqual((len(self.calls), self.pauses), (1, []))

    def test_a_push_is_sent_once(self):
        record = self.claim.record
        with self.broken("push", 99), self.assertRaises(RefStoreError):
            SharedAuthority(self.store).release(record.resource, record.generation, record.run_id)
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
