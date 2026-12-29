"""#906: a run settles its own open status comment or label change, so its finished work is not refused."""
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import unquote

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
os.environ.setdefault("PR_CHAIN_CONFIG", fixture_config.path())
loader = importlib.machinery.SourceFileLoader("prchain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader))
loader.exec_module(pc)

import shared_steps  # noqa: E402
import shared_visibility  # noqa: E402
from shared_publisher import PendingEffect, Publisher  # noqa: E402
from shared_visibility import Visibility  # noqa: E402
from test_shared_checkpoint import git, make_finish_context, make_pr_claim_fixture  # noqa: E402

CONFIG = {"stage_labels": {}}
WAITS = {"group": "waiting", "means": "waits"}


class OwnOpenWrite(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (_, self.repo, self.resource, self.head, _, self.policy, _, self.authority,
         self.info) = make_pr_claim_fixture(self.root / "remote", 906)
        self.comments, self.labels, self.network, self.lost_answers = [], [], True, 0
        patcher = patch.object(shared_visibility.github, "run", self.github)
        patcher.start()
        self.addCleanup(patcher.stop)

    def github(self, args, *, input=None, check=True, **_more):  # noqa: A002 -- the name github.run uses
        method, path = args[2], args[3]
        if path == "user":
            return SimpleNamespace(stdout='{"login": "bot"}')
        rows = self.labels if path.endswith("/labels") else self.comments
        if method == "GET" and "/labels/" in path:  # the repository has every label that is asked for
            return SimpleNamespace(stdout=json.dumps({"name": unquote(path.rsplit("/", 1)[1])}))
        if method == "GET":
            return SimpleNamespace(stdout=json.dumps([rows]))
        if not self.network or self.lost_answers:
            self.lost_answers = max(0, self.lost_answers - 1)
            raise ConnectionError("no answer")
        body = json.loads(input)
        if path.endswith("/labels"):
            rows += [{"name": name} for name in body["labels"]]
            return SimpleNamespace(stdout=json.dumps(rows))  # GitHub answers with all labels of the pull request
        rows.append({"id": len(rows) + 1, "user": {"login": "bot"}, "body": body["body"]})
        return SimpleNamespace(stdout=json.dumps(rows[-1]))

    def claim(self):
        return self.authority.read(self.resource)

    def lose_a_comment(self):
        self.network = False
        with self.assertRaises(PendingEffect):
            Visibility(self.authority, self.claim(), CONFIG).event("heartbeat:6", message="worker heartbeat 6")
        self.network = True
        self.assertEqual(self.claim().record.pending_effect["kind"], "stage-comment")

    def lose_a_label(self):
        path = f"repos/{self.resource.repository}/issues/{self.resource.number}/labels"
        details = {"path": path, "label": "pr-chain/audit", "action": "add"}

        def send():
            raise ConnectionError("no answer")

        with self.assertRaises(PendingEffect):
            Publisher(self.authority, self.claim()).perform("stage:audit", "stage-label", details, send)

    def test_the_next_event_drops_a_lost_comment(self):
        self.lose_a_comment()
        Visibility(self.authority, self.claim(), CONFIG).event("heartbeat:7", message="worker heartbeat 7")
        self.assertIsNone(self.claim().record.pending_effect)
        self.assertEqual([row["body"].split("\n")[0] for row in self.comments], ["worker heartbeat 7"])

    def test_the_next_event_confirms_a_comment_that_arrived(self):
        self.lose_a_comment()
        marker = self.claim().record.pending_effect["details"]["marker"]
        self.comments.append({"id": 41, "user": {"login": "bot"}, "body": "worker heartbeat 6\n\n" + marker})
        Visibility(self.authority, self.claim(), CONFIG).event("heartbeat:7", message="worker heartbeat 7")
        self.assertIn(41, self.claim().record.effect_results.values())

    def test_the_next_event_sends_a_lost_label_again(self):
        self.lose_a_label()
        Visibility(self.authority, self.claim(), CONFIG).event("heartbeat:7", message="worker heartbeat 7")
        self.assertIsNone(self.claim().record.pending_effect)
        self.assertEqual(self.labels, [{"name": "pr-chain/audit"}])

    def test_one_lost_answer_does_not_cost_the_event_that_closes_a_run(self):
        ctx, _ = make_finish_context(self.root / "host", self.repo, self.authority, self.resource, self.policy, self.info,
                                     self.head, "run-a", {"head": self.head})
        ctx.shared.config = {**self.policy, "github": CONFIG}
        self.lost_answers = 1
        self.assertTrue(shared_steps._visibility(ctx, ctx.shared.owner, "complete:READY", message="shared run ended"))
        self.assertEqual((len(self.comments), self.claim().record.pending_effect), (1, None))

    def push(self):
        (self.repo / "file.txt").write_text("the finished correction\n", encoding="utf-8")
        git(self.repo, "commit", "-qam", "fix: the finished correction")
        snapshot = self.claim()
        owner = SimpleNamespace(authority=self.authority, snapshot=snapshot, resource=self.resource, kind="pr", number=906,
                                generation=snapshot.record.generation, run_id="run-a", supervisor=None,
                                publisher=Publisher(self.authority, snapshot))
        with patch.object(pc, "_shared_owner_context", return_value=owner), \
                patch.object(pc, "CFG", SimpleNamespace(slug=self.resource.repository)), \
                patch.object(pc, "STOPFILE", self.root / "STOP"), patch.object(pc, "SHARED_BATCH_PUBLISHER", None), \
                patch.object(pc.config, "SHARED_CONFIG", {"github": CONFIG}):
            return pc._shared_git_push(["git", "push", "origin", f"HEAD:{snapshot.record.owned_branch_ref}"], cwd=self.repo)

    def test_a_finished_commit_is_pushed_after_a_lost_comment(self):
        self.lose_a_comment()
        pushed = self.push()
        self.assertEqual(pushed.returncode, 0, pushed.stderr)
        self.assertEqual(git(self.repo, "ls-remote", "origin", self.claim().record.owned_branch_ref).split()[0],
                         git(self.repo, "rev-parse", "HEAD"))

    def test_a_refused_finished_commit_is_reoffered_without_another_fixer(self):
        stage = self.root / "stage"
        git(self.repo, "worktree", "add", "--detach", str(stage), self.head)
        (stage / "file.txt").write_text("finished correction\n", encoding="utf-8")
        git(stage, "commit", "-qam", "fix: the finished correction")
        finished = git(stage, "rev-parse", "HEAD")
        report = self.root / "report"
        report.mkdir()
        (report / "fix-report.md").write_text("FIXED\n", encoding="utf-8")
        verdict = self.root / "verdict.md"
        verdict.write_text("- P1 bin/pr-chain:1 - fixture finding\n", encoding="utf-8")
        claim = self.claim()
        ownership = []

        def assert_owned():
            if not ownership:
                raise RuntimeError("ownership is not currently verified")

        owner = SimpleNamespace(authority=self.authority, snapshot=claim, resource=self.resource, kind="pr", number=906,
                                generation=claim.record.generation, run_id=claim.record.run_id,
                                supervisor=SimpleNamespace(assert_owned=assert_owned),
                                publisher=Publisher(self.authority, claim))

        def drop(path, **_options):
            if path.exists():
                git(self.repo, "worktree", "remove", "--force", str(path))

        with patch.object(pc, "WORK", self.root / "work"), patch.object(pc, "CHECKOUT", self.repo), \
                patch.object(pc, "STOPFILE", self.root / "STOP"), patch.object(pc, "wt_for", return_value=stage), \
                patch.object(pc, "drop_wt", drop), patch.object(pc, "make_wt", lambda *_args, **_options: None), \
                patch.object(pc, "pr_info", return_value=self.info), \
                patch.object(pc, "branch_head", return_value=self.head), \
                patch.object(pc, "fetch", return_value=self.head), patch.object(pc, "issues_text", return_value=""), \
                patch.object(pc, "public_pr_body", return_value=""), patch.object(pc, "pr_body_guidance", return_value=""), \
                patch.object(pc, "ci_evidence", return_value=""), patch.object(pc, "render", return_value=""), \
                patch.object(pc, "_shared_owner_context", return_value=owner), \
                patch.object(pc, "CFG", SimpleNamespace(slug=self.resource.repository, branch="main",
                                                         changelog_forbidden=set())), \
                patch.object(pc.config, "SHARED_CONFIG", {"github": CONFIG}), \
                patch.object(pc, "ledger", lambda **_row: None), patch.object(pc, "ruff_added", lambda *_args: []):
            first = pc.fix(906, 1, "stub", verdict, self.head, None, done_in=report)
            self.assertIsNone(first[0])
            self.assertIn("ownership is unconfirmed", first[1])
            self.assertFalse(stage.exists())
            ownership.append(True)
            with patch.object(pc, "run_agent", side_effect=AssertionError("a new fixer ran")):
                pushed, note = pc.fix(906, 2, "stub", verdict, self.head, None)

        self.assertEqual((pushed, note), (finished, "pushed retained fixer commit"))
        self.assertEqual(git(self.repo, "ls-remote", "origin", owner.snapshot.record.owned_branch_ref).split()[0], finished)

    def test_an_open_merge_still_stops_the_push(self):
        with self.assertRaises(PendingEffect):
            Publisher(self.authority, self.claim()).perform(
                "land", "github-land", {"repository": self.resource.repository}, lambda: 1 / 0)
        self.assertIn("is unresolved", self.push().stderr)

    def end(self, lose):
        ctx, _ = make_finish_context(self.root / "host", self.repo, self.authority, self.resource, self.policy, self.info,
                                     self.head, "run-a", {"head": self.head})
        logs = []
        ctx.pc.log, ctx.pc.RETRYABLE, ctx.head, ctx.first_head = logs.append, ("RECOVERY-RETRY",), self.head, self.head
        with patch.object(shared_steps, "_visibility", lambda *_args, **_more: None):
            shared_steps._publish_checkpoint_from_worktree(ctx, ctx.shared.owner, self.repo)
            lose()
            with patch("shared_checkpoint.OWNERSHIP_WAIT", 0):
                ended = shared_steps.finish(ctx, "BATCH-READY", WAITS)
        record = self.claim().record
        self.assertEqual((ended, record.lifecycle.value, record.pending_effect), ("BATCH-READY", "waiting", None), logs)

    def test_the_end_of_a_run_drops_its_lost_comment(self):
        self.end(self.lose_a_comment)

    def test_the_end_of_a_run_sends_its_lost_label_again(self):
        self.end(self.lose_a_label)
        self.assertEqual(self.labels, [{"name": "pr-chain/audit"}])

    def test_the_end_of_a_run_leaves_the_write_of_another_run(self):
        self.lose_a_comment()
        ctx, _ = make_finish_context(self.root / "host", self.repo, self.authority, self.resource, self.policy, self.info,
                                     self.head, "run-a", {"head": self.head})
        ctx.shared.owner.run_id = "run-b"
        self.assertFalse(shared_steps._own_write_is_finished(ctx, ctx.shared.owner, 0))
        self.assertIsNotNone(self.claim().record.pending_effect)

    def test_a_claim_that_was_taken_over_is_not_mistaken_for_its_own(self):
        self.lose_a_comment()
        ctx, _ = make_finish_context(self.root / "host", self.repo, self.authority, self.resource, self.policy, self.info,
                                     self.head, "run-a", {"head": self.head})
        mine = self.claim()
        other = replace(mine, record=replace(mine.record, generation="another", run_id="run-b", pending_effect=None))
        with patch.object(self.authority, "read", return_value=other):
            self.assertFalse(shared_steps._reconcile_pending_effect(ctx, mine))
        self.assertEqual(ctx.shared.owner.snapshot.record.run_id, "run-a")


if __name__ == "__main__":
    unittest.main()
