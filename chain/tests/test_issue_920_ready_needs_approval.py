"""#920: READY never stands for a pull request whose screens or dependency change nobody approved yet."""
import re
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chain_steps
import shared_steps

PR, HEAD, GATE_AT = 920, "a" * 40, "2026-01-01T10:00:00Z"
SCREEN, CODE = [{"path": "web/page.tsx"}], [{"path": "tool.py"}]


class ReadyNeedsApproval(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.saved = {"status": "running"}
        self.signal = Mock(return_value=(None, None))
        self.needs_human = False
        self.pc = SimpleNamespace(
            STOPFILE=SimpleNamespace(exists=lambda: False), RETRYABLE=(), DRY=False, UI_RE=re.compile(r"\.tsx$"),
            HUMAN_LABEL="human-approved", state_path=lambda _pr: Path(scratch.name) / "STATE.json", branch_head=lambda info: info["headRefOid"],
            classify_dependency_pr=lambda _info: SimpleNamespace(needs_human=self.needs_human),
            set_state=lambda _pr, **fields: self.saved.update(fields), human_signal=self.signal, log=Mock())

    def context(self, files=CODE, *, land=True, no_human=False, vision_ok=False, state=None):
        return SimpleNamespace(
            pc=self.pc, pr=PR, head=HEAD, why="", prev={}, counts=defaultdict(int), approved=None,
            info={"state": "OPEN", "headRefOid": HEAD, "files": files}, ui=files is SCREEN,
            dep=SimpleNamespace(needs_human=self.needs_human), a=SimpleNamespace(land=land, no_human=no_human, vision_ok=vision_ok),
            external_entry="resume", external_context={},
            shared=SimpleNamespace(enabled=True, verified=True, owner=SimpleNamespace(kind="pr"), resume_status=None,
                                   restored_state={"saved_state": state or {"status": "READY", "head": HEAD}}))

    def test_a_run_that_still_has_to_ask_does_not_save_ready(self):
        self.assertEqual(chain_steps.mark_ready(self.context(SCREEN), {}), "human_gate")
        self.assertEqual(self.saved, {"status": "running", "head": HEAD, "why": ""})
        self.needs_human = True
        self.assertEqual(chain_steps.mark_ready(self.context(no_human=True), {}), "human_gate")
        self.assertEqual(self.saved["status"], "running")

    def test_a_run_that_has_nothing_to_ask_saves_ready(self):
        self.assertEqual(chain_steps.mark_ready(self.context(), {}), "land")
        self.assertEqual(self.saved, {"status": "READY", "head": HEAD, "why": ""})
        self.saved.clear()
        self.assertEqual(chain_steps.mark_ready(self.context(land=False), {}), "no_land")
        self.assertEqual(self.saved["status"], "READY")

    def test_an_old_ready_save_without_the_approval_starts_over(self):
        ctx = self.context(SCREEN)
        self.assertEqual(shared_steps.shared_resume_dispatch(ctx, {}), "new_pr")
        self.assertEqual((ctx.prev, ctx.shared.resume_status), ({}, None))
        asked = {"status": "READY", "head": HEAD, "gate_head": HEAD, "gate_at": GATE_AT}
        self.assertEqual(shared_steps.shared_resume_dispatch(self.context(SCREEN, state=asked), {}), "new_pr")
        self.needs_human = True
        self.assertEqual(shared_steps.shared_resume_dispatch(self.context(no_human=True), {}), "new_pr")

    def test_an_old_ready_save_with_the_approval_or_without_screens_lands(self):
        self.assertEqual(shared_steps.shared_resume_dispatch(self.context(), {}), "resume_land_audit")
        for waived in ({"no_human": True}, {"vision_ok": True}):
            self.assertEqual(shared_steps.shared_resume_dispatch(self.context(SCREEN, **waived), {}), "resume_land_audit")
        self.signal.return_value = ("approved", GATE_AT)
        asked = {"status": "READY", "head": HEAD, "gate_head": HEAD, "gate_at": GATE_AT}
        self.assertEqual(shared_steps.shared_resume_dispatch(self.context(SCREEN, state=asked), {}), "resume_land_audit")

    def test_an_approval_that_was_taken_back_stops_a_landing_that_waited(self):
        asked = {"head": HEAD, "gate_head": HEAD, "gate_at": GATE_AT}
        for state in ({**asked, "status": "WAITING-CI"}, {**asked, "status": "LAND-STOPPED"}):
            with self.subTest(status=state["status"]):
                ctx = self.context(SCREEN, state=state)
                ctx.info["labels"] = [{"name": "human-approved"}]
                self.assertEqual(shared_steps.shared_resume_dispatch(ctx, {}), "resume_land_try")
                ctx = self.context(SCREEN, state=state)
                ctx.info["labels"] = []
                self.assertEqual(shared_steps.shared_resume_dispatch(ctx, {}), "new_pr")
        never_asked = {"status": "WAITING-CI", "head": HEAD, "gate_head": HEAD}
        self.assertEqual(shared_steps.shared_resume_dispatch(self.context(state=never_asked), {}), "resume_land_try")
        before_the_review = {**asked, "status": "WAITING-CI", "ci_wait": "review"}
        self.assertEqual(shared_steps.shared_resume_dispatch(self.context(SCREEN, state=before_the_review), {}), "resume_stop_check")

    def test_an_approval_or_file_list_that_cannot_be_read_lands_nothing(self):
        self.signal.side_effect = RuntimeError("TLS handshake timeout")
        asked = {"status": "READY", "head": HEAD, "gate_head": HEAD, "gate_at": GATE_AT}
        ctx = self.context(SCREEN, state=asked)
        self.assertEqual(shared_steps.shared_resume_dispatch(ctx, {}), "unknown")
        self.assertIn("TLS handshake timeout", ctx.why)
        ctx = self.context()
        del ctx.info["files"]
        self.assertEqual(shared_steps.shared_resume_dispatch(ctx, {}), "unknown")


if __name__ == "__main__":
    unittest.main()
