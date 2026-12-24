"""#729: a comment or batch request that GitHub refused does not block its pull requests for good."""
import json
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import github
import shared_publisher
import shared_visibility
from shared_authority import GitPushRefStore, ResourceIdentity, ResourceKind, SharedAuthority
from shared_batch import BatchPublisher
from shared_publisher import Confirmed, Unknown, reconcile_pending_publication
from shared_visibility import Visibility

CONFIG = {"stage_labels": {}}
REPO = "sample/example"


class RefusedRequests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        subprocess.run(["git", "init", "-q", "--bare", str(root / "origin")], check=True)
        self.hosts = []
        for name in ("first", "second"):
            subprocess.run(["git", "clone", "-q", str(root / "origin"), str(root / name)], check=True, capture_output=True)
            self.hosts.append(SharedAuthority(GitPushRefStore(root / name), verify_delay_seconds=0))
        self.comments, self.failure = [], None

    def request(self, method, path, body=None, **_kwargs):
        if path == "user":
            return {"login": "bot"}
        if method == "GET":
            return list(self.comments)
        if self.failure:
            raise self.failure
        self.comments.append({"id": len(self.comments) + 1, "user": {"login": "bot"}, "body": body["body"]})
        return self.comments[-1]

    def claim(self, number=9):
        return self.hosts[0].acquire(ResourceIdentity(REPO, ResourceKind.PR, number), "machine-a", f"run-{number}")

    def pending(self, number=9):
        return self.hosts[1].read(ResourceIdentity(REPO, ResourceKind.PR, number))

    def post(self, claim, failure):
        self.failure = failure
        with self.assertRaises(type(failure) if isinstance(failure, github.Limited) else shared_publisher.PendingEffect):
            Visibility(self.hosts[0], claim, CONFIG, request=self.request).event("started", message="starting review")
        self.failure = None

    def later(self, seconds=shared_visibility.LABEL_RETRY_SECONDS + 60):
        return patch.object(shared_visibility.time, "time", return_value=time.time() + seconds)

    def recover(self, snapshot, *, resend=True):
        return reconcile_pending_publication(self.hosts[1], snapshot, CONFIG, visibility_request=self.request, resend=resend)

    # a comment

    def test_a_comment_the_rate_limit_refused_leaves_nothing_pending(self):
        claim = self.claim()
        self.post(claim, github.Limited("core", time.time() + 60))
        self.assertIsNone(self.pending().record.pending_effect)
        Visibility(self.hosts[0], claim, CONFIG, request=self.request).event("started", message="starting review")
        self.assertEqual(len(self.comments), 1)

    def test_a_comment_github_does_not_have_is_dropped_once_its_worker_is_silent(self):
        self.post(self.claim(), ConnectionError("no answer"))
        with self.later():
            self.assertTrue(self.recover(self.pending()))
        self.assertIsNone(self.pending().record.pending_effect)
        self.assertEqual(self.comments, [])

    def test_a_recent_comment_and_a_dry_run_drop_nothing(self):
        self.post(self.claim(), ConnectionError("no answer"))
        self.assertFalse(self.recover(self.pending()))
        with self.later():
            self.assertFalse(self.recover(self.pending(), resend=False))
        self.assertEqual(self.pending().record.pending_effect["kind"], "stage-comment")

    def test_a_comment_that_arrived_is_confirmed(self):
        self.post(self.claim(), ConnectionError("the answer was lost"))
        pending = self.pending()
        self.comments.append({"id": 7, "user": {"login": "bot"},
                              "body": "text\n\n" + pending.record.pending_effect["details"]["marker"]})
        with self.later():
            self.assertTrue(self.recover(pending))
        self.assertIn(7, self.pending().record.effect_results.values())

    def test_a_worker_that_came_back_keeps_its_operation(self):
        claim = self.claim()
        self.post(claim, ConnectionError("no answer"))
        old = self.pending()
        self.hosts[0].heartbeat(claim.record.resource, claim.record.generation, claim.record.run_id)
        with self.later():
            self.assertFalse(self.recover(old))
        self.assertIsNotNone(self.pending().record.pending_effect)

    # a batch request

    def batch(self):
        def send():
            raise ConnectionError("no answer")

        details = {"repository": REPO, "head": "merge-flow/batch-20260101-000000", "base": "main", "marker": "<!-- m -->",
                   "login": "bot"}
        with self.assertRaises(shared_publisher.PendingEffect):
            BatchPublisher(self.hosts[0], [self.claim(n) for n in (3, 4)]).perform("open", "github-pr-create", details, send)

    def answer(self, *pages):
        return patch.object(github, "run", return_value=types.SimpleNamespace(stdout=json.dumps(list(pages)), returncode=0))

    def pull(self, number):
        return {"html_url": f"https://github.com/{REPO}/pull/{number}", "user": {"login": "bot"}, "body": "x\n<!-- m -->",
                "base": {"ref": "main"}, "head": {"ref": "merge-flow/batch-20260101-000000", "repo": {"full_name": REPO}}}

    def held(self):
        return [self.pending(n).record.pending_effect is not None for n in (3, 4)]

    def test_a_batch_request_github_does_not_have_frees_every_member(self):
        self.batch()
        with self.answer([]), self.later():
            self.assertTrue(self.recover(self.pending(3)))
        self.assertEqual(self.held(), [False, False])

    def test_a_recent_batch_request_and_a_dry_run_drop_nothing(self):
        self.batch()
        with self.answer([]):
            self.assertFalse(self.recover(self.pending(3)))
            with self.later():
                self.assertFalse(self.recover(self.pending(3), resend=False))
        self.assertEqual(self.held(), [True, True])

    def test_one_member_with_a_live_worker_keeps_the_batch_request(self):
        self.batch()
        member = self.pending(4).record
        with self.later(), patch.object(self.hosts[0], "_utc_ms_clock", return_value=int(shared_visibility.time.time() * 1000)):
            self.hosts[0].heartbeat(member.resource, member.generation, member.run_id)
        with self.answer([]), self.later():
            self.assertFalse(self.recover(self.pending(3)))
        self.assertEqual(self.held(), [True, True])

    def test_two_matches_drop_nothing_and_one_match_is_confirmed(self):
        self.batch()
        with self.answer([self.pull(1), self.pull(2)]), self.later():
            self.assertFalse(self.recover(self.pending(3)))
        self.assertEqual(self.held(), [True, True])
        with self.answer([self.pull(1)]), self.later():
            self.assertTrue(self.recover(self.pending(3)))
        self.assertIn("open", self.pending(4).record.effect_results)

    def test_a_pull_request_with_the_marker_from_another_account_drops_nothing(self):
        self.batch()
        with self.answer([{**self.pull(1), "user": {"login": "someone-else"}}]), self.later():
            self.assertFalse(self.recover(self.pending(3)))
        self.assertEqual(self.held(), [True, True])

    def test_an_unreadable_answer_drops_nothing(self):
        self.batch()
        with patch.object(github, "run", side_effect=github.GitHubError("bad gateway", 502)), self.later(), \
                self.assertRaises(github.GitHubError):
            self.recover(self.pending(3))
        self.assertEqual(self.held(), [True, True])

    def test_other_callers_still_see_no_confirmation(self):
        with self.answer([]):
            found = shared_publisher._find_created_pr({"repository": REPO, "head": "b", "base": "main", "marker": "m", "login": "bot"})
        self.assertNotIsInstance(found, Confirmed)
        self.assertIsNot(found, Unknown)


if __name__ == "__main__":
    unittest.main()
