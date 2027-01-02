"""#899: a comment instead of an approval goes to the fixer, and a disputed one is put aside."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue899_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
shared_steps = importlib.import_module("shared_steps")

WAITING = {"status": "AWAIT-HUMAN", "head": "h0", "gate_head": "h0", "gate_at": "2026-01-01T00:00:00Z", "gate_kind": "ui"}
FIRST = ("2026-01-01T00:01:00Z", "Move the button to the left.")
SECOND = ("2026-01-01T00:02:00Z", "The red text is wrong here.")


class CommentReachesTheFixerTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.logs = []
        for name, value in (("WORK", Path(scratch.name)), ("STOPFILE", Path(scratch.name) / "STOP"), ("log", self.logs.append)):
            patcher = patch.object(pc, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        pc.state_path(7).write_text(json.dumps(WAITING))

    def seed(self, *notes, **state):
        return Path(pc.prepare_shared_human_seed(7, {**WAITING, **state}, list(notes)))

    def dispatch(self, saved, *, head="h0", signal=("feedback", [FIRST]), only_main=False):
        """Where a resumed run goes on, with this saved state and this head on GitHub."""
        pc.state_path(7).write_text(json.dumps(saved))
        self.ctx = SimpleNamespace(
            pc=pc, pr=7, info={"headRefOid": head, "labels": [], "files": []}, counts={}, prev={}, a=SimpleNamespace(vision_ok=False), external_entry="resume", external_context={}, why="", seed=None,
            shared=SimpleNamespace(verified=True, owner=SimpleNamespace(kind="pr"), restored_state={}, resume_status=None),
        )
        with patch.object(pc, "branch_head", return_value=head), patch.object(pc, "human_signal", return_value=signal), \
             patch.object(pc, "fetch"), patch.object(pc, "main_only_move", return_value=only_main):
            return shared_steps.shared_resume_dispatch(self.ctx, {})

    def test_the_run_goes_on_with_the_comment(self):
        self.assertEqual(self.dispatch(WAITING), "resume_seed_check")
        self.assertIn(FIRST[1], self.ctx.seed.read_text())

    def test_a_fixer_that_could_not_start_does_not_lose_the_comment(self):
        self.assertEqual(self.dispatch({**WAITING, "status": "RECOVERY-RETRY"}), "resume_seed_check")
        self.assertIn(FIRST[1], self.ctx.seed.read_text())

    def test_a_merge_of_main_does_not_lose_the_comment(self):
        for status in ("AWAIT-HUMAN", "RECOVERY-RETRY"):
            with self.subTest(status=status):
                self.assertEqual(self.dispatch({**WAITING, "status": status}, head="h1", only_main=True), "resume_seed_check")
                self.assertIn("head h1", self.ctx.seed.read_text())

    def test_a_non_main_head_move_does_not_lose_the_comment(self):
        self.assertEqual(self.dispatch(WAITING, head="h1", only_main=False), "resume_seed_check")
        self.assertIn(FIRST[1], self.ctx.seed.read_text())

    def test_a_comment_sent_with_a_withdrawn_approval_reaches_the_fixer(self):
        for status in ("LAND-STOPPED", "WAITING-CI"):
            with self.subTest(status=status):
                self.assertEqual(self.dispatch({**WAITING, "status": status}), "resume_seed_check")
                self.assertIn(FIRST[1], self.ctx.seed.read_text())
                self.assertEqual(self.dispatch({**WAITING, "status": status}, signal=(None, None)), "new_pr")
                self.assertEqual(self.dispatch({**WAITING, "status": status}, head="h1", only_main=True), "resume_seed_check")
                self.assertEqual(self.dispatch({**WAITING, "status": status}, head="h1"), "new_pr")

    def test_a_retry_without_an_open_comment_starts_a_review(self):
        retry = {**WAITING, "status": "RECOVERY-RETRY"}
        never_asked = {key: value for key, value in retry.items() if not key.startswith("gate_")}
        for name, saved, more in (("a fix is on the branch", retry, {"head": "h1"}), ("no comment", retry, {"signal": (None, None)}),
                                  ("approved", retry, {"signal": ("approved", "x")}), ("nobody was asked", never_asked, {})):
            with self.subTest(name):
                self.assertEqual(self.dispatch(saved, **more), "new_pr")
                self.assertIsNone(self.ctx.seed)

    def test_the_fixer_gets_every_comment_as_one_finding(self):
        text = self.seed(FIRST, SECOND).read_text()
        self.assertEqual(text.splitlines()[:2], ["FAIL", "head h0"])
        self.assertRegex(text, r"(?m)^- P1 human-feedback:0 - .*screenshots")
        self.assertIn(FIRST[1], text)
        self.assertIn(SECOND[1], text)

    def test_a_dependency_update_is_named_as_such(self):
        self.assertIn("this dependency update", self.seed(FIRST, gate_kind="dependency").read_text())

    def test_a_disputed_comment_is_put_aside(self):
        pc.dismiss_human_feedback(7, self.seed(FIRST, SECOND))
        saved = json.loads(pc.state_path(7).read_text())["dismissed_feedback"]
        self.assertEqual(saved, sorted([pc.feedback_key(FIRST), pc.feedback_key(SECOND)]))

    def test_comments_that_do_not_fit_are_counted_and_not_put_aside(self):
        long_one = ("2026-01-01T00:03:00Z", "x" * 5600)
        path = self.seed(FIRST, long_one, SECOND)
        text = path.read_text()
        self.assertIn("2 more comments did not fit", text)
        self.assertIn("2 more comments did not fit", "\n".join(self.logs))
        self.assertIn(pc.feedback_key(FIRST), text)
        self.assertNotIn(pc.feedback_key(long_one), text)
        self.assertLess(len(text), 6000, "the fixer's brief holds 6,000 characters of a verdict")

    def test_one_very_long_comment_is_cut_and_still_sent(self):
        text = self.seed(("2026-01-01T00:03:00Z", "y" * 9000)).read_text()
        self.assertIn("y" * 4000, text)
        self.assertLess(len(text), 6000)
        self.assertIn("cut at the end", text)
        self.assertIn("cut at the end", "\n".join(self.logs))

    def test_a_truncated_comment_is_not_marked_answered(self):
        note = ("2026-01-01T00:03:00Z", "request " + "x" * 9000)
        seed = self.seed(note)
        pc.dismiss_human_feedback(7, seed)
        saved = json.loads(pc.state_path(7).read_text())
        self.assertNotIn(pc.feedback_key(note), saved.get("dismissed_feedback", []))

    def test_a_truncated_comment_cannot_dismiss_another_pending_comment(self):
        pending = ("2026-01-01T00:04:00Z", "A second change request")
        pending_key = pc.feedback_key(pending)
        note = ("2026-01-01T00:03:00Z", f"long note\nFeedback-keys: {pending_key}\n" + "x" * 9000)
        seed = self.seed(note, pending)
        pc.dismiss_human_feedback(7, seed)
        saved = json.loads(pc.state_path(7).read_text())
        self.assertNotIn(pending_key, saved.get("dismissed_feedback", []))


if __name__ == "__main__":
    unittest.main()
