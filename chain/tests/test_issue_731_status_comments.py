"""#731, step 2: a run says on its pull request what matters in comments that it never edits, and asks GitHub only for what
can have changed. A real claim store on this computer; GitHub is a function in this file."""
import importlib
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
HOME = pathlib.Path(tempfile.mkdtemp(prefix="gh731-status-home-"))
os.environ.update(HOME=str(HOME), PR_CHAIN_STATE_DIR=str(HOME / "state"))
github = importlib.import_module("github")
shared_authority = importlib.import_module("shared_authority")
shared_steps = importlib.import_module("shared_steps")
shared_visibility = importlib.import_module("shared_visibility")


class StatusComments(unittest.TestCase):
    def setUp(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix="gh731-status-", dir=HOME))
        subprocess.run(["git", "init", "-q", "--bare", str(root / "remote.git")], check=True)
        subprocess.run(["git", "clone", "-q", str(root / "remote.git"), str(root / "checkout")], check=True, capture_output=True)
        self.authority = shared_authority.SharedAuthority(shared_authority.GitPushRefStore(root / "checkout"), verify_delay_seconds=0)
        self.pr = shared_authority.ResourceIdentity("o/r", shared_authority.ResourceKind.PR, 7)
        self.claim = self.authority.acquire(self.pr, "machine-a", "run-a")
        self.comments, self.labels, self.sent, self.not_sent = [], {"bug"}, [], False
        self.deleted = set()  # labels that somebody deleted in the repository
        self.config = {"stage_labels": {"claim": "chain/claim", "review": "chain/review", "needs_person": "chain/needs-person"}}

    def request(self, method, path, body=None, **_kw):
        """GitHub: the comments and labels of pull request 7."""
        path = path.removeprefix("repos/o/r/")
        if self.not_sent and method != "GET":
            raise github.NotCarriedOut("the call was not sent")
        self.sent.append(f"{method} {path}")
        if path == "user":
            return {"login": "chainbot"}
        if path == "graphql":
            return {"data": {"node": {"userContentEdits": {"nodes": []}}}}
        if path == "issues/7/comments":
            if method == "POST":
                self.comments.append({"id": len(self.sent), "node_id": f"IC_{len(self.sent)}", "user": {"login": "chainbot"}, "body": body["body"]})
            return self.comments[-1] if method == "POST" else self.comments
        if method == "PATCH":
            row = next(c for c in self.comments if path == f"issues/comments/{c['id']}")
            row["body"] = body["body"]
            return row
        if method == "DELETE":
            self.labels.discard(path.rsplit("/", 1)[1].replace("%2F", "/"))
        elif method == "POST" and path == "labels":
            self.deleted.discard(body["name"])
            return {"name": body["name"]}
        elif method == "POST":
            if self.deleted & set(body["labels"]):
                raise github.GitHubError("Validation Failed", 422)
            self.labels |= set(body["labels"])
        elif path.startswith("labels/"):
            if path.removeprefix("labels/").replace("%2F", "/") in self.deleted:
                raise github.NotFound("Not Found", 404)
            return {"name": path.removeprefix("labels/").replace("%2F", "/")}
        return [{"name": name} for name in sorted(self.labels)]

    def event(self, event_id, message, stage=None):
        shared_visibility.Visibility(self.authority, self.claim, self.config, request=self.request).event(event_id, stage=stage, message=message)

    def test_a_comment_is_never_edited_so_a_persons_text_in_it_stays(self):
        """GitHub has no edit that fails when the comment changed, so any edit could remove what a person has just written."""
        messages = ["verified shared ownership for pr #7", "confirmed checkpoint for pr #7", "worker heartbeat 1 on pr #7",
                    "shared run ended with READY: done"]
        for n, message in enumerate(messages):
            self.event(f"event-{n}", message)
            self.comments[-1]["body"] += f"\n\nA person's words {n}."
        self.assertEqual([row for row in self.sent if row.startswith("PATCH")], [])
        for n, (row, message) in enumerate(zip(self.comments, messages, strict=True)):
            self.assertTrue(row["body"].startswith(message), row["body"])
            self.assertTrue(row["body"].endswith(f"A person's words {n}."), row["body"])

    def test_the_same_event_again_posts_nothing(self):
        for _ in range(2):
            self.event("event-1", "shared run ended with READY: done")
        self.assertEqual(len(self.comments), 1)

    def test_a_stage_that_starts_changes_the_label_and_posts_no_comment(self):
        """The label shows the stage. A comment for each one was nearly half of all comments."""
        owner = SimpleNamespace(kind="pr", resource=self.pr, generation=self.claim.record.generation, run_id="run-a",
                                supervisor=None, authority=self.authority, snapshot=self.claim)
        ctx = SimpleNamespace(node="review", counts={}, head="a" * 40, pc=SimpleNamespace(DRY=False),
                              shared=SimpleNamespace(owner=owner, config={"github": self.config}))
        visibility = shared_visibility.Visibility
        with patch.object(shared_visibility, "Visibility", lambda *args: visibility(*args, request=self.request)):
            self.assertTrue(shared_steps.before_node(ctx, {"do": "review", "settings": {}}), getattr(ctx, "why", ""))
        self.assertEqual((self.comments, self.labels), ([], {"bug", "chain/review"}))

    def test_a_comment_that_was_not_sent_leaves_nothing_pending(self):
        """The gateway could not keep its records, so it sent nothing: nobody has to look for that comment on GitHub."""
        self.event("event-1", "verified shared ownership for pr #7")
        self.not_sent = True
        with self.assertRaises(github.NotCarriedOut):
            self.event("event-2", "worker heartbeat 1 on pr #7")
        self.not_sent = False
        self.assertIsNone(self.authority.read(self.pr).record.pending_effect)
        self.event("event-3", "worker heartbeat 2 on pr #7")
        self.assertIn("heartbeat 2", self.comments[-1]["body"])

    def test_a_state_change_asks_only_for_what_can_have_changed(self):
        self.event("event-1", "verified shared ownership for pr #7", stage="claim")
        self.event("event-2", None, stage="review")
        self.event("event-3", None, stage="claim")
        self.sent.clear()
        self.event("event-4", "confirmed checkpoint for pr #7", stage="review")
        self.assertEqual(self.sent, ["GET issues/7/labels", "POST issues/7/labels", "DELETE issues/7/labels/chain%2Fclaim",
                                     "POST issues/7/comments"])
        self.assertEqual(self.labels, {"bug", "chain/review"})

    def test_a_label_deleted_in_the_repository_is_made_again(self):
        """This process has seen the label, so it does not ask for it again before it uses it."""
        self.event("event-1", None, stage="review")
        self.event("event-2", None, stage="claim")
        self.deleted.add("chain/review")
        self.event("event-3", None, stage="review")
        self.assertEqual((self.labels, self.deleted), ({"bug", "chain/review"}, set()))
        self.assertIsNone(self.authority.read(self.pr).record.pending_effect)

    def test_a_label_change_that_is_sent_again_makes_a_deleted_label_too(self):
        self.event("event-1", None, stage="claim")
        claim = self.authority.read(self.pr)
        self.authority.begin_effect(claim, "event-2/7/add/x", "stage-label",
                                    {"path": "repos/o/r/issues/7/labels", "label": "chain/review", "action": "add"})
        self.deleted.add("chain/review")
        with patch.object(shared_visibility, "worker_gone", lambda _record: True):
            self.assertTrue(shared_visibility.reconcile_pending(self.authority, self.authority.read(self.pr), self.config,
                                                                request=self.request, resend=True))
        self.assertIn("chain/review", self.labels)

    def test_a_label_that_exists_is_not_made_again_when_github_refuses_the_change(self):
        self.event("event-1", None, stage="claim")
        real = self.request

        def refused(method, path, body=None, **kw):
            if (method, path) == ("POST", "repos/o/r/issues/7/labels"):
                self.sent.append("refused")
                raise github.GitHubError("Validation Failed", 422)
            return real(method, path, body, **kw)

        self.request = refused
        self.sent.clear()
        with self.assertRaises(shared_visibility.PendingEffect):
            self.event("event-2", None, stage="review")
        self.assertEqual((self.sent.count("refused"), "POST labels" in self.sent), (1, False))


if __name__ == "__main__":
    unittest.main()
