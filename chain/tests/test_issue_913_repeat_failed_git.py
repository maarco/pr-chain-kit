"""#913: a read or a push that fails for a moment is repeated; a refusal is not."""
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
    def broken(self, command, times, returncode=128, stderr=FAULT, stdout=""):
        """Let the first calls of one git command fail; the rest reach the real repository."""
        real, self.calls = shared_authority.run_git, []

        def run(argv, **kwargs):
            if argv[3] == command:
                self.calls.append(command)
                if len(self.calls) <= times:
                    return subprocess.CompletedProcess(argv, returncode, stdout, stderr)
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

    def release(self):
        record = self.claim.record
        return SharedAuthority(self.store).release(record.resource, record.generation, record.run_id)

    def test_a_push_that_github_did_not_take_is_sent_again(self):
        for returncode in (128, shared_authority.GIT_TIMEOUT_RC):
            with self.subTest(returncode), self.broken("push", 1, returncode):
                self.claim = self.release()
                self.assertEqual(self.store.read_ref(self.ref), self.claim.oid)
                self.assertEqual(len(self.calls), 2)
            self.claim = SharedAuthority(self.store).acquire(
                self.claim.record.resource, "host", "again", expected_oid=self.claim.oid, allow_released=True)

    def test_a_push_that_lands_late_counts_as_sent(self):
        real, late = shared_authority.run_git, []

        def run(argv, **kwargs):
            if argv[3] == "push":
                late.append(argv)
                if len(late) == 1:
                    return subprocess.CompletedProcess(argv, shared_authority.GIT_TIMEOUT_RC, "", "git push timed out after 60s")
                real(argv, **kwargs)  # the first one lands now, just before the second
            return real(argv, **kwargs)

        with mock.patch.object(shared_authority, "run_git", side_effect=run):
            released = self.release()
        self.assertEqual((len(late), self.store.read_ref(self.ref)), (2, released.oid))

    def test_a_push_stops_after_a_lasting_fault_a_refusal_or_a_second_timeout(self):
        timeout = shared_authority.GIT_TIMEOUT_RC
        refused = "!\tabc:refs/heads/x\t[remote rejected] (protected branch hook declined)\n"
        for returncode, stdout, sent in ((128, "", 3), (1, refused, 1), (timeout, "", 2)):
            with self.subTest(sent=sent), self.broken("push", 99, returncode, stdout=stdout), self.assertRaises(RefStoreError):
                self.release()
            self.assertEqual(len(self.calls), sent)
            self.assertEqual(self.store.read_ref(self.ref), self.claim.oid)


if __name__ == "__main__":
    unittest.main()
