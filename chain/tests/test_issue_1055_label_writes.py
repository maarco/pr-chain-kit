"""#1055: a label change does not move the claim, and an approved pull request keeps the label that says so."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import github
import shared_steps
import shared_visibility
from shared_publisher import PendingEffect, Publisher
from shared_visibility import Visibility
from test_shared_checkpoint import make_finish_context, make_pr_claim_fixture

LABELS = {"audit": "chain/audit", "ready": "chain/ready", "land": "chain/land", "batch_ready": "chain/batch-ready"}
CONFIG = {"stage_labels": LABELS, "stage_aliases": {}}


class LabelWrites(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (_, self.repo, self.resource, self.head, _, self.policy, _, self.authority,
         self.info) = make_pr_claim_fixture(self.root / "remote", 1055)
        self.labels, self.defined = ["triage", "chain/audit"], {*LABELS.values()}
        self.comments, self.lost = [], 0
        patcher = patch.object(shared_visibility.github, "run", self.github)
        patcher.start()
        self.addCleanup(patcher.stop)

    def github(self, args, *, input=None, check=True, **_more):  # noqa: A002 -- the name github.run uses
        method, path = args[2], args[3]
        body, answer = json.loads(input) if input else None, []
        if path == "user":
            answer = {"login": "bot"}
        elif "/issues/" not in path:  # the repository's own list of labels
            if method == "POST":
                self.defined.add(body["name"])
                answer = body
            elif unquote(path.rsplit("/", 1)[1]) not in self.defined:
                raise github.NotFound("no such label", 404)
            else:
                answer = {"name": unquote(path.rsplit("/", 1)[1])}
        elif method == "GET":
            answer = [self.comments if path.endswith("/comments") else [{"name": name} for name in self.labels]]
        elif path.endswith("/comments"):
            self.comments.append({"id": len(self.comments) + 1, "user": {"login": "bot"}, "body": body["body"]})
            answer = self.comments[-1]
        elif self.lost:
            self.lost -= 1
            raise ConnectionError("no answer")
        elif method == "POST":
            self.labels += [name for name in body["labels"] if name not in self.labels]
            answer = [{"name": name} for name in self.labels]
        else:
            self.labels.remove(unquote(path.rsplit("/", 1)[1]))
            answer = [{"name": name} for name in self.labels]
        return SimpleNamespace(stdout=json.dumps(answer))

    def claim(self):
        return self.authority.read(self.resource)

    def event(self, stage, message=None):
        Visibility(self.authority, self.claim(), CONFIG).event(f"stage:{stage}", stage=stage, message=message)

    def test_only_the_comment_of_a_stage_change_moves_the_claim(self):
        store, moves = self.authority.store, []
        real = store.compare_and_swap

        def move(updates, **more):
            moves.append(sorted(updates))
            return real(updates, **more)

        with patch.object(store, "compare_and_swap", move):
            self.event("ready", "starting ready")
        self.assertEqual(self.labels, ["triage", "chain/ready"])
        self.assertEqual([row["body"].split("\n")[0] for row in self.comments], ["starting ready"])
        self.assertEqual(len(moves), 2, "the claim moves once before and once after the comment, and for nothing else")

    def test_a_label_the_repository_does_not_have_is_created_without_moving_the_claim(self):
        self.defined.clear()
        before = self.claim().oid
        self.event("ready")
        self.assertEqual((self.labels, self.defined), (["triage", "chain/ready"], {"chain/ready"}))
        self.assertEqual(self.claim().oid, before)

    def test_a_lost_label_does_not_block_the_claim(self):
        self.lost = 1
        with self.assertRaises(Exception):
            self.event("ready")
        self.assertIsNone(self.claim().record.pending_effect)
        self.event("land")
        self.assertEqual(self.labels, ["triage", "chain/land"])

    def test_a_missing_legacy_label_definition_does_not_block_the_next_event(self):
        self.defined.clear()
        path = f"repos/{self.resource.repository}/labels"

        def lost_reply():
            raise ConnectionError("lost reply")

        with self.assertRaises(PendingEffect):
            Publisher(self.authority, self.claim()).perform(
                "legacy-missing-definition", "label-definition", {"path": path, "label": "chain/ready"}, lost_reply)
        self.event("ready")
        self.assertIsNone(self.claim().record.pending_effect)
        self.assertEqual(self.labels, ["triage", "chain/ready"])
        self.assertIn("chain/ready", self.defined)

    def context(self, node):
        ctx, _ = make_finish_context(self.root / "host", self.repo, self.authority, self.resource, self.policy, self.info,
                                     self.head, "run-a", {"head": self.head})
        ctx.shared.config, ctx.node = {**self.policy, "github": CONFIG}, node
        return ctx

    def test_one_lost_answer_does_not_cost_the_stage_change(self):
        self.lost = 1
        ctx = self.context("land")
        self.assertTrue(shared_steps._visibility(ctx, ctx.shared.owner, "stage:land", stage="land"))
        self.assertEqual(self.labels, ["triage", "chain/land"])

    def test_a_label_github_never_takes_still_fails_the_event(self):
        self.lost = 9
        ctx = self.context("land")
        with self.assertRaises((PendingEffect, ConnectionError)):
            shared_steps._visibility(ctx, ctx.shared.owner, "stage:land", stage="land")

    def test_two_unconfirmed_label_attempts_leave_a_durable_fence(self):
        self.lost = 9
        ctx = self.context("ready")
        with self.assertRaises((PendingEffect, ConnectionError)):
            shared_steps._visibility(ctx, ctx.shared.owner, "stage:ready", stage="ready")
        pending = self.claim().record.pending_effect
        self.assertIsNotNone(pending)
        self.assertEqual(pending["kind"], "stage-label")
        self.assertEqual(pending["details"], {
            "path": f"repos/{self.resource.repository}/issues/{self.resource.number}/labels",
            "label": "chain/ready",
            "action": "add",
        })

    def take_over(self):
        old = self.claim().record
        free = self.authority.release(self.resource, old.generation, old.run_id)
        self.authority.acquire(self.resource, "machine-b", "run-b", allow_released=True, expected_oid=free.oid)

    def test_a_worker_that_lost_its_claim_changes_no_label(self):
        old = self.claim()
        self.take_over()
        with self.assertRaises(shared_visibility.LostOwnership):
            Visibility(self.authority, old, CONFIG).event("stage:land", stage="land")
        self.assertEqual(self.labels, ["triage", "chain/audit"])

    def test_a_claim_lost_after_the_labels_were_read_changes_no_label(self):
        real = self.github

        def slow(args, **more):
            answer = real(args, **more)
            if args[2] == "GET" and args[3].endswith("/issues/1055/labels") and self.claim().record.run_id == "run-a":
                self.take_over()
            return answer

        with patch.object(shared_visibility.github, "run", slow), self.assertRaises(shared_visibility.LostOwnership):
            self.event("land")
        self.assertEqual(self.labels, ["triage", "chain/audit"])

    def test_a_claim_lost_after_the_labels_were_read_does_not_create_a_definition(self):
        self.defined.clear()
        real = self.github

        def slow(args, **more):
            answer = real(args, **more)
            if args[2] == "GET" and args[3].endswith("/issues/1055/labels") and self.claim().record.run_id == "run-a":
                self.take_over()
            return answer

        with patch.object(shared_visibility.github, "run", slow), self.assertRaises(shared_visibility.LostOwnership):
            self.event("land")
        self.assertNotIn("chain/land", self.defined)

    def test_a_claim_lost_during_definition_lookup_prevents_later_label_writes(self):
        for label_exists in (True, False):
            with self.subTest(label_exists=label_exists):
                case = LabelWrites()
                case.setUp()
                if not label_exists:
                    case.defined.clear()
                initial_labels = list(case.labels)
                real = case.github

                def slow(args, **more):
                    definition_read = (args[2] == "GET" and "/issues/" not in args[3]
                                       and args[3].endswith("/labels/chain%2Fland"))
                    try:
                        answer = real(args, **more)
                    except github.NotFound:
                        if definition_read:
                            case.take_over()
                        raise
                    if definition_read:
                        case.take_over()
                    return answer

                try:
                    with patch.object(shared_visibility.github, "run", slow), self.assertRaises(
                            shared_visibility.LostOwnership):
                        case.event("land")
                    self.assertEqual(case.labels, initial_labels)
                    self.assertEqual("chain/land" in case.defined, label_exists)
                finally:
                    case.doCleanups()

    def test_an_approved_pull_request_keeps_its_label_at_the_end_of_the_run(self):
        ctx = self.context("land")
        ended = shared_steps.finish(ctx, "BATCH-READY", {"group": "waiting", "means": "waits"})
        record = self.claim().record
        self.assertEqual((ended, record.lifecycle.value), ("BATCH-READY", "waiting"))
        self.assertEqual(self.labels, ["triage", "chain/batch-ready"])
        self.assertIn(f"confirmed checkpoint for pr #{self.resource.number}",
                      [row["body"].split("\n")[0] for row in self.comments])


if __name__ == "__main__":
    unittest.main()
