"""An approval, status or ready change GitHub never received must not hold the claim for good (#1166)."""
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import github
import shared_landing
from shared_authority import (
    GitPushRefStore,
    ResourceIdentity,
    ResourceKind,
    SharedAuthority,
)
from shared_batch import BatchPublisher
from shared_publisher import PendingEffect, Publisher, reconcile_pending_publication

REPO, HEAD = "sample/example", "a" * 40
APPROVE = ["api", "-X", "POST", f"repos/{REPO}/pulls/7/reviews", "-f", f"commit_id={HEAD}"]
WRITES = {
    "approve": APPROVE,
    "status": ["api", "-X", "POST", f"repos/{REPO}/statuses/{HEAD}"],
    "ready": ["pr", "ready", "7", "-R", REPO],
    "merge": ["pr", "merge", "7", "-R", REPO, "--merge", "--match-head-commit", HEAD],
}


class UnsentLandingWriteTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        def git(*args):
            subprocess.run(["git", *map(str, args)], check=True, capture_output=True)
        git("init", "--bare", root / "origin")
        self.hosts = []
        for name in ("first", "second"):
            git("clone", root / "origin", root / name)
            self.hosts.append(SharedAuthority(GitPushRefStore(root / name), verify_delay_seconds=0))
        self.sent = []
        patch.object(github, "run", self.github).start()
        patch.object(github, "guard_for").start()
        self.addCleanup(patch.stopall)

    def github(self, args, **kwargs):
        """The connection drops before GitHub takes the write; reads show nothing happened."""
        args = list(args)
        if args[0] == "pr" or args[1] == "-X":
            self.sent.append(args)
            return subprocess.CompletedProcess(args, 1, "", "connection reset")
        if "--slurp" in args:
            return subprocess.CompletedProcess(args, 0, "[[]]", "")
        return subprocess.CompletedProcess(
            args, 0, f'{{"state": "open", "draft": true, "head": {{"sha": "{HEAD}"}}, "base": {{"ref": "main"}}}}', "")

    def claim(self, number=7):
        return self.hosts[0].acquire(ResourceIdentity(REPO, ResourceKind.PR, number), "machine-a", "run-a")

    def land(self, publisher, action, number=7):
        args = [arg.replace("pulls/7/", f"pulls/{number}/") if isinstance(arg, str) else arg for arg in WRITES[action]]
        if args[:2] == ["pr", action]:
            args[2] = str(number)
        with self.assertRaises(PendingEffect):
            shared_landing.run(publisher, REPO, number, HEAD, "reviewer", args, None, base="main")

    def reconcile(self, number=7, *, later=3600, resend=True):
        snapshot = self.hosts[1].read(ResourceIdentity(REPO, ResourceKind.PR, number))
        now = time.time()
        with patch("time.time", return_value=now + later):
            return reconcile_pending_publication(self.hosts[1], snapshot, {}, resend=resend)

    def pending(self, number=7):
        return self.hosts[0].read(ResourceIdentity(REPO, ResourceKind.PR, number)).record.pending_effect

    def test_dead_worker_unsent_write_is_dropped_and_sent_again_later(self):
        for number, action in ((10, "approve"), (11, "status"), (12, "ready")):
            with self.subTest(action):
                self.land(Publisher(self.hosts[0], self.claim(number)), action, number)
                self.assertTrue(self.reconcile(number))
                self.assertIsNone(self.pending(number))
                snap = self.hosts[0].read(ResourceIdentity(REPO, ResourceKind.PR, number))
                before = len(self.sent)
                self.land(Publisher(self.hosts[0], snap), action, number)
                self.assertEqual(len(self.sent), before + 1, "the later run must decide and send again")

    def test_live_worker_dry_run_and_merge_keep_the_intent(self):
        self.land(Publisher(self.hosts[0], self.claim()), "approve")
        self.assertFalse(self.reconcile(later=0))
        self.assertFalse(self.reconcile(resend=False))
        self.assertIsNotNone(self.pending())
        self.assertTrue(self.reconcile())
        snap = self.hosts[0].read(ResourceIdentity(REPO, ResourceKind.PR, 7))
        self.land(Publisher(self.hosts[0], snap), "merge")
        self.assertFalse(self.reconcile())
        self.assertIsNotNone(self.pending())

    def test_batch_members_are_all_dropped(self):
        members = [self.claim(7), self.claim(8)]
        self.land(BatchPublisher(self.hosts[0], members), "approve")
        self.assertTrue(self.reconcile(8))
        self.assertIsNone(self.pending(7))
        self.assertIsNone(self.pending(8))

    def test_batch_drop_keeps_pending_if_worker_heartbeats_during_reconcile(self):
        from shared_visibility import worker_gone

        members = [self.claim(7), self.claim(8)]
        self.land(BatchPublisher(self.hosts[0], members), "approve")
        revived = set()

        def heartbeat_after_stale_check(record):
            if record.resource in revived:
                return worker_gone(record)
            self.assertTrue(worker_gone(record))
            current = self.hosts[1].read(record.resource)
            self.hosts[1].heartbeat(record.resource, current.record.generation, current.record.run_id)
            revived.add(record.resource)
            return True

        with patch("shared_visibility.worker_gone", side_effect=heartbeat_after_stale_check):
            self.reconcile(7)
        self.assertIsNotNone(self.pending(7))
        self.assertIsNotNone(self.pending(8))


if __name__ == "__main__":
    unittest.main()
