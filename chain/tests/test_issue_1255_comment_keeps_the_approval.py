"""#1255: a run that goes on with a person's comment skips pr_open. It must still get the picture review, and it must still
ask a person before it lands. The real resume dispatch and the real gate step; no agent and no GitHub."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue1255_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
chain_steps = importlib.import_module("chain_steps")
shared_steps = importlib.import_module("shared_steps")

PR, HEAD = 1255, "a" * 40
ASKED = {"head": HEAD, "gate_head": HEAD, "gate_at": "2026-01-01T00:00:00Z"}
COMMENT = ("feedback", [("2026-01-01T00:01:00Z", "Please change this.")])
SCREEN = {"files": [{"path": "web/page.tsx"}]}
MAJOR = {"files": [{"path": "requirements.txt"}], "author": {"login": "dependabot[bot]"}, "title": "Bump thing from 1.0.0 to 2.0.0"}
CODE = {"files": [{"path": "tool.py"}]}
# every saved status that can lead to the comment route
STATUSES = ("AWAIT-HUMAN", "RECOVERY-RETRY", "LAND-STOPPED", "WAITING-CI", "READY")


class CommentKeepsTheApproval(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        for name, value in (("WORK", Path(scratch.name)), ("STOPFILE", Path(scratch.name) / "STOP"), ("log", lambda *_: None),
                            ("UI_RE", re.compile(r"\.tsx$")), ("human_signal", lambda *_: COMMENT), ("fetch", lambda *_: None),
                            ("main_only_move", lambda *_: True), ("branch_head", lambda info: info["headRefOid"]),
                            ("is_our_author", lambda _login: True)):
            patcher = patch.object(pc, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def context(self, change, *, head=HEAD, **flags):
        ctx = SimpleNamespace(
            pc=pc, pr=PR, why="", seed=None, approved=None, counts=defaultdict(int), external_entry="resume", external_context={},
            a=SimpleNamespace(**{"land": True, "no_human": False, "vision_ok": False, **flags}),
            shared=SimpleNamespace(enabled=True, verified=True, owner=SimpleNamespace(kind="pr"), restored_state={}, resume_status=None))
        chain_steps.init(ctx)
        ctx.info = {"state": "OPEN", "headRefOid": head, "labels": [], "author": {"login": "someone"}, "title": "", "body": "", **change}
        return ctx

    def comment(self, change, status="AWAIT-HUMAN", **options):
        """The run that goes on after a comment. Returns (route, context)."""
        pc.state_path(PR).write_text(json.dumps({**ASKED, "status": status}))
        ctx = self.context(change, **options)
        return shared_steps.shared_resume_dispatch(ctx, {}), ctx

    def test_control_a_normal_start_asks_a_person(self):
        for name, change, answer in (("screens", SCREEN, "human_gate"), ("dependency", MAJOR, "human_gate"), ("code", CODE, "land")):
            with self.subTest(name):
                ctx = self.context(change)
                self.assertEqual(chain_steps.pr_open(ctx, {}), "ok")
                self.assertEqual(chain_steps.mark_ready(ctx, {}), answer)

    def test_a_run_after_a_comment_asks_a_person(self):
        for name, change in (("screens", SCREEN), ("dependency", MAJOR)):
            for status in STATUSES:
                with self.subTest(name, status=status):
                    route, ctx = self.comment(change, status)
                    self.assertEqual((route, chain_steps.mark_ready(ctx, {})), ("resume_seed_check", "human_gate"))

    def test_a_comment_followed_by_a_merge_of_main_asks_a_person(self):
        route, ctx = self.comment(SCREEN, head="b" * 40)
        self.assertEqual((route, chain_steps.mark_ready(ctx, {})), ("resume_seed_check", "human_gate"))

    def test_changed_screens_get_the_picture_review_again(self):
        self.assertEqual(chain_steps.ui_needed(self.comment(SCREEN)[1], {}), "yes")
        self.assertEqual(chain_steps.ui_needed(self.comment(SCREEN, vision_ok=True)[1], {}), "no")
        self.assertEqual(chain_steps.ui_needed(self.comment(CODE)[1], {}), "no")

    def test_a_file_list_that_cannot_be_read_lands_nothing(self):
        for status in STATUSES:
            with self.subTest(status=status):
                route, ctx = self.comment({}, status)
                self.assertEqual(route, "unknown")
                self.assertIn("files", ctx.why)

    def test_a_run_that_waited_for_a_model_lands_nothing_without_the_file_list(self):
        for name, change, route in (("read", SCREEN, "model_limit_resume_review"), ("unreadable", {}, "unknown")):
            with self.subTest(name):
                pc.state_path(PR).write_text(json.dumps({**ASKED, "status": "MODEL-LIMIT"}))
                ctx = self.context(change)
                ctx.shared.restored_state = {
                    "node": "review", "head": HEAD, "stage_context": {"ui": False, "need_ui": False},
                }
                self.assertEqual(shared_steps.shared_resume_dispatch(ctx, {}), route)
                if route != "unknown":  # a save that wrongly says "no screens" does not take the question away
                    self.assertEqual(chain_steps.ui_needed(ctx, {}), "yes")
                    self.assertEqual(chain_steps.mark_ready(ctx, {}), "human_gate")


if __name__ == "__main__":
    unittest.main()
