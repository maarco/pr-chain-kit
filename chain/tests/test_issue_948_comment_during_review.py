"""#948: comments added during a re-review reach the fixer before a new gate."""
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import fixture_config  # noqa: I001

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue948_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chain_steps

PR = 948
OLD_HEAD = "a" * 40
NEW_HEAD = "b" * 40
SAVED = {
    "status": "AWAIT-HUMAN",
    "gate_head": OLD_HEAD,
    "gate_at": "2026-12-01T10:00:00Z",
    "gate_kind": "ui",
    "gate_comment": 77,
    "dismissed_feedback": ["answered-before-this-review"],
}
NOTE = ("2026-12-01T10:05:00Z", "Please fix the caption alignment.")


class CommentDuringRereviewTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.state_path = Path(scratch.name) / "STATE.json"
        self.state_path.write_text(json.dumps(SAVED))
        self.seed = Path(scratch.name) / "human.md"
        self.pc = SimpleNamespace(
            state_path=Mock(return_value=self.state_path),
            human_signal=Mock(return_value=("feedback", [NOTE])),
            prepare_shared_human_seed=Mock(return_value=self.seed),
            human_gate=Mock(return_value="AWAIT-HUMAN"),
            dependency_human_gate=Mock(),
        )
        self.ctx = SimpleNamespace(
            pc=self.pc,
            pr=PR,
            head=NEW_HEAD,
            ui=True,
            dep=SimpleNamespace(needs_human=False),
            a=SimpleNamespace(vision_ok=False),
            ui_vp="new-screenshots.md",
            summary_vp=None,
            vp=None,
        )

    def test_comment_during_review_reaches_fixer_before_new_screenshots(self):
        self.assertEqual(chain_steps.human_gate(self.ctx, {}), "feedback")

        self.assertEqual(self.ctx.seed, self.seed)
        self.pc.human_signal.assert_called_once_with(PR, SAVED)
        self.pc.prepare_shared_human_seed.assert_called_once_with(
            PR, {**SAVED, "gate_head": NEW_HEAD}, [NOTE]
        )
        self.pc.human_gate.assert_not_called()

    def test_no_new_comment_posts_the_screenshots_as_before(self):
        self.pc.human_signal.return_value = (None, None)

        self.assertEqual(chain_steps.human_gate(self.ctx, {}), "ended")

        self.pc.human_gate.assert_called_once_with(PR, NEW_HEAD, "new-screenshots.md", self.ctx.a)
        self.assertEqual(self.ctx.ended, "AWAIT-HUMAN")

    def test_successfully_fixed_comment_is_not_queued_again(self):
        note = {
            "user": {"login": "owner"},
            "created_at": NOTE[0],
            "body": NOTE[1],
        }
        def events(path):
            return [note] if path.endswith("/issues/948/comments") else []

        client = SimpleNamespace(pr=lambda _pr: {"labels": []})
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        state_path = Path(scratch.name) / "STATE.json"
        state_path.write_text(json.dumps({**SAVED, "dismissed_feedback": []}))
        fixed_head = "c" * 40

        with (
            patch.object(pc, "state_path", return_value=state_path),
            patch.object(pc, "gh_events", side_effect=events),
            patch.object(pc, "gh_client", return_value=client),
            patch.object(pc, "TRUSTED", {"owner"}),
            patch.object(pc, "fix", return_value=(fixed_head, "fixed")),
            patch.object(pc, "log"),
            patch.object(pc, "human_gate", return_value="AWAIT-HUMAN"),
        ):
            ctx = SimpleNamespace(
                pc=pc,
                pr=PR,
                head=NEW_HEAD,
                ui=True,
                dep=SimpleNamespace(needs_human=False),
                a=SimpleNamespace(vision_ok=False, fix_model="test-model"),
                ui_vp="new-screenshots.md",
                summary_vp=None,
                vp=None,
                counts={"rounds": 1},
                seed=None,
                fixed_in=None,
                src="",
                class_note="",
            )

            self.assertEqual(chain_steps.human_gate(ctx, {}), "feedback")
            ctx.vp, ctx.seed, ctx.src = ctx.seed, None, "human feedback"
            self.assertEqual(chain_steps.agent_fix(ctx, {}), "fixed")
            ctx.head = fixed_head

            self.assertEqual(chain_steps.human_gate(ctx, {}), "ended")
            saved = json.loads(state_path.read_text())
            self.assertEqual(saved["dismissed_feedback"], [pc.feedback_key(NOTE)])


if __name__ == "__main__":
    raise SystemExit(unittest.main())
