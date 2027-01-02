"""#1033: an approval that a pull request no longer needs does not stop its merge.

A pull request built on another one was asked for an approval of screens that came from the lower one. After the lower
one is merged, it changes no screen, but the saved question stayed and took it out of the merge group.
"""
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import fixture_config  # puts chain/ on sys.path

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue1033_chain", str(ROOT / "bin" / "pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

import chain_steps  # noqa: E402
import shared_steps  # noqa: E402

PR, OLD, HEAD = 41, "a" * 40, "b" * 40
SCREEN = {"path": "packages/kollabor-webui/frontend/src/page.tsx", "additions": 1, "deletions": 0}
CODE = {"path": "tool.py", "additions": 1, "deletions": 0}
ASKED = {"status": "running", "gate_head": OLD, "gate_at": "2026-01-01T10:00:00Z", "gate_kind": "ui", "gate_comment": 7}


class OldGate(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.file = Path(scratch.name) / "STATE.json"
        self.live = self.row([CODE])
        self.breaking = False
        for name, value in {
            "state_path": lambda _pr: self.file, "DRY": False, "log": lambda *_a: None, "UI_RE": pc.re.compile(r"\.tsx$"),
            "pr_info": lambda _pr, fresh=False: self.read(),
            "classify_dependency_pr": lambda _info: SimpleNamespace(needs_human=self.breaking, is_dep=self.breaking),
        }.items():
            patcher = patch.object(pc, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def read(self):
        if isinstance(self.live, Exception):
            raise self.live
        return self.live

    @staticmethod
    def row(files, *, head=HEAD, labels=()):
        return {"number": PR, "state": "OPEN", "isDraft": False, "headRefOid": head, "files": files,
                "labels": [{"name": label} for label in labels], "reviewDecision": "APPROVED"}

    def ready(self, saved=ASKED, *, ui=False, **options):
        """The step before the landing, then what the merge group would say about the saved work."""
        self.file.write_text(json.dumps(saved))
        ctx = SimpleNamespace(
            pc=pc, pr=PR, head=HEAD, why="", approved=None, ui=ui, info=self.live,
            dep=SimpleNamespace(needs_human=self.breaking), shared=SimpleNamespace(enabled=True),
            a=SimpleNamespace(**{"land": True, "no_human": False, "vision_ok": False, **options}))
        way = chain_steps.mark_ready(ctx, {})
        self.saved = json.loads(self.file.read_text())
        return way, pc.approval_withdrawn(self.row([CODE]), self.saved)

    def test_a_question_that_is_no_longer_needed_does_not_stop_the_merge(self):
        self.assertEqual(self.ready(), ("land", None))
        self.assertEqual(self.saved["gate_head"], OLD, "the landing sets the approved head itself")

    def test_another_computer_does_not_bring_the_old_question_back(self):
        self.ready()
        ctx = SimpleNamespace(pc=pc, pr=PR, node="mark_ready", counts={}, head=HEAD, first_head=HEAD,
                              shared=SimpleNamespace(owner=SimpleNamespace(kind="pr", number=PR), enabled=True))
        saved = shared_steps._checkpoint_workflow_state(ctx)
        self.file.write_text(json.dumps({**ASKED, **saved["saved_state"], **saved["gate_evidence"]}))
        self.assertIsNone(pc.approval_withdrawn(self.row([CODE]), json.loads(self.file.read_text())))

    def shared(self, local, question):
        """The merge group's look at one member: its save on this computer beside the shared one."""
        self.file.write_text(json.dumps(local))
        shared = {"saved_state": {"status": "BATCH-READY", "gate_head": HEAD, "gate_at": question, "gate_kind": "ui" if question else ""}}
        with patch.object(pc, "_shared_batch_manifest", lambda *_a: shared), patch.object(pc, "is_our_author", lambda _login: True):
            merged = pc._shared_batch_gate_state(None, None, None, PR, self.row([CODE]))
        return [pc.approval_withdrawn(self.row([CODE]), state) for state in (merged, json.loads(self.file.read_text()))]

    def test_an_older_save_on_this_computer_does_not_bring_the_question_back(self):
        old = {**ASKED, "status": "BATCH-READY", "gate_head": HEAD, "retries": 2}
        self.assertEqual(self.shared(old, ""), [None, None])
        self.assertEqual(json.loads(self.file.read_text())["retries"], 2, "the rest of the local save stays")

    def test_an_open_question_in_both_saves_still_stops_it(self):
        old = {**ASKED, "status": "BATCH-READY", "gate_head": HEAD}
        for why in self.shared(old, ASKED["gate_at"]):
            self.assertIn("is missing", why or "")

    def test_screens_that_nobody_approved_still_stop_it(self):
        self.live = self.row([SCREEN])
        self.assertEqual(self.ready(ui=True)[0], "human_gate")
        for name, options in {"a person waived the pictures": {"vision_ok": True}, "no person asked": {"no_human": True}}.items():
            with self.subTest(name):
                way, why = self.ready(ui=True, **options)
                self.assertEqual(way, "land")
                self.assertIn("is missing", why or "")

    def test_a_screen_that_the_last_fix_added_still_stops_it(self):
        self.live = self.row([CODE, SCREEN])
        self.assertIn("is missing", self.ready()[1] or "")

    def test_a_dependency_change_that_needs_a_person_still_stops_it(self):
        self.breaking = True
        self.assertEqual(self.ready()[0], "human_gate")
        self.assertEqual(self.saved["gate_at"], ASKED["gate_at"])

    def test_a_file_list_that_is_not_sure_keeps_the_question(self):
        for name, live in {"empty": self.row([]), "of another head": self.row([CODE], head=OLD),
                           "unreadable": RuntimeError("HTTP 502")}.items():
            with self.subTest(name):
                self.live = live
                way, why = self.ready()
                self.assertEqual(way, "land")
                self.assertIn("is missing", why or "")

    def test_without_a_saved_question_nothing_is_read_or_changed(self):
        self.live = AssertionError("no read is needed")
        self.assertEqual(self.ready({"status": "running"}), ("land", None))
        self.assertNotIn("gate_at", self.saved)


if __name__ == "__main__":
    unittest.main()
