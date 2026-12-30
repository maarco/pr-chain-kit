"""A stage label that never reached GitHub is sent again once its worker is gone, so its PR is not held forever."""
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps
import shared_visibility
from shared_authority import GitPushRefStore, ResourceIdentity, ResourceKind, SharedAuthority
from shared_publisher import PendingEffect, Publisher
from shared_visibility import reconcile_pending

CONFIG = {"stage_labels": {"review": "chain/review", "carry": "chain/carry"}}


class PendingLabelRetry(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        subprocess.run(["git", "init", "-q", "--bare", str(root / "origin")], check=True)
        self.hosts = []
        for name in ("first", "second"):
            subprocess.run(["git", "clone", "-q", str(root / "origin"), str(root / name)], check=True, capture_output=True)
            self.hosts.append(SharedAuthority(GitPushRefStore(root / name), verify_delay_seconds=0))
        self.labels, self.writes, self.down = {"chain/carry"}, [], True

    def request(self, method, path, body=None, **_kwargs):
        if method == "GET":
            if path.endswith("/issues/9/labels"):
                return [{"name": name} for name in sorted(self.labels)]
            return {"name": path.rsplit("/", 1)[-1].replace("%2F", "/")}
        if self.down:
            raise ConnectionError("GitHub did not answer")
        self.writes.append(method)
        if method == "POST":
            self.labels.update(body["labels"])
            return [{"name": name} for name in self.labels]
        self.labels.discard(path.rsplit("/", 1)[-1].replace("%2F", "/"))

    def interrupted(self):
        """A worker of a release before #1055 dies while its label request fails: the change is on record in its claim.
        Another controller then reads the claim."""
        claim = self.hosts[0].acquire(ResourceIdentity("sample/example", ResourceKind.PR, 9), "machine-a", "run-a")
        path = "repos/sample/example/issues/9/labels"
        label, action = ("chain/carry", "remove") if "chain/review" in self.labels else ("chain/review", "add")
        with self.assertRaises(PendingEffect):
            Publisher(self.hosts[0], claim).perform(
                "started", "stage-label", {"path": path, "label": label, "action": action},
                lambda: self.request("POST", path, {"labels": [label]}))
        self.down = False
        pending = self.hosts[1].read(claim.record.resource)
        self.assertEqual(pending.record.pending_effect["kind"], "stage-label")
        return pending

    def recover(self, pending, *, later, resend=True):
        now = time.time() + (shared_visibility.LABEL_RETRY_SECONDS + 60 if later else 0)
        with patch.object(shared_visibility.time, "time", return_value=now):
            return reconcile_pending(self.hosts[1], pending, CONFIG, request=self.request, resend=resend)

    def test_a_lost_label_is_sent_again_after_the_wait(self):
        pending = self.interrupted()
        self.assertTrue(self.recover(pending, later=True))
        self.assertIn("chain/review", self.labels)
        self.assertIsNone(self.hosts[1].read(pending.record.resource).record.pending_effect)

    def test_a_lost_removal_is_sent_again_after_the_wait(self):
        self.labels.add("chain/review")
        pending = self.interrupted()
        self.assertEqual(pending.record.pending_effect["details"]["action"], "remove")
        self.assertTrue(self.recover(pending, later=True))
        self.assertEqual((self.labels, self.writes), ({"chain/review"}, ["DELETE"]))

    def test_a_dry_run_writes_nothing(self):
        pending = self.interrupted()
        for dry, sent in ((True, 0), (False, 1)):
            ctx = types.SimpleNamespace(pc=types.SimpleNamespace(DRY=dry, REPO="sample/example"),
                                        shared=types.SimpleNamespace(config={"github": CONFIG}))
            with patch.object(shared_steps, "_authority", return_value=self.hosts[1]), \
                    patch.object(shared_visibility.time, "time", return_value=time.time() + 7200), \
                    patch.object(shared_visibility.reconcile_pending, "__kwdefaults__",
                                 {"request": self.request, "resend": False}):
                shared_steps._reconcile_pending_effect(ctx, pending)
            self.assertEqual(len(self.writes), sent, f"dry run: {dry}")

    def test_a_recent_label_may_still_belong_to_a_live_worker(self):
        pending = self.interrupted()
        self.assertFalse(self.recover(pending, later=False))
        self.assertEqual(self.writes, [])

    def test_a_claim_that_moved_on_is_left_alone(self):
        pending = self.interrupted()
        self.assertTrue(self.recover(pending, later=True))
        self.labels, self.writes = {"chain/carry"}, []
        self.assertFalse(self.recover(pending, later=True))
        self.assertEqual(self.writes, [])


if __name__ == "__main__":
    unittest.main()
