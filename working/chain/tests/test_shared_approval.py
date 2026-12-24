"""The optional screenshot-only decision is bound to the actual evidence and PR head."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared_approval import screenshot_decision, seal_evidence


class ScreenshotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        d = Path(temp.name) / "r1-ui"
        (d / "shots").mkdir(parents=True)
        (d / "shots/view.png").write_bytes(b"fixture")
        self.verdict = d / "ui-verdict.md"
        self.verdict.write_text("PASS\n")
        self.head = "d" * 40
        seal_evidence(self.verdict, self.head)
        self.policy = {"agent_screenshot_approval": {"enabled": True, "model": "fixture"}}
        self.pc = Mock(DRY=False, CAPS={"ui": 20})
        self.pc.parse_verdict.return_value = "PASS"
        self.pc.has_readonly_proof.return_value = True
        self.pc.branch_head.return_value = self.head
        self.pc.resolve_cmd.side_effect = lambda model: model
        self.pc.render.return_value = "inspect the evidence"
        self.pc.run_agent.side_effect = self.decide
        self.ctx = SimpleNamespace(pc=self.pc, ui=True, head=self.head, dep=None, pr=12, ui_vp=self.verdict,
                                   shared=SimpleNamespace(config={"github": {}}, owner=Mock()), a=SimpleNamespace(land=True))
        visibility = patch("shared_approval.Visibility")
        self.visible = visibility.start()
        self.addCleanup(visibility.stop)

    def decide(self, role, model, brief, cwd, outdir, pr, *, allow_fallback, worker_read_only_paths):
        self.assertEqual((role, model, allow_fallback), ("ui", "fixture", False))
        self.assertEqual(worker_read_only_paths, (self.verdict.parent / "shots",))
        self.assertEqual((worker_read_only_paths[0] / "view.png").read_bytes(), b"fixture")
        evidence = json.loads((outdir / "evidence.json").read_text())
        digest = hashlib.sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        (outdir / "decision.json").write_text(json.dumps({"verdict": "PASS", "head": self.head, "evidence_sha256": digest}))
        return {"rc": 0}

    def test_enabled_exact_pass_preserves_land_flag(self):
        self.assertEqual(screenshot_decision(self.ctx, self.policy), "approved_land")
        self.ctx.a.land = False
        self.assertEqual(screenshot_decision(self.ctx, self.policy), "approved_no_land")
        self.assertEqual(self.visible.return_value.event.call_count, 2)

    def test_disabled_dependency_and_missing_proof(self):
        self.policy["agent_screenshot_approval"]["enabled"] = False
        self.assertEqual(screenshot_decision(self.ctx, self.policy), "human_required")
        self.policy["agent_screenshot_approval"]["enabled"] = True
        self.ctx.dep = SimpleNamespace(needs_human=True)
        self.assertEqual(screenshot_decision(self.ctx, self.policy), "dependency_human")
        self.ctx.dep = None
        self.pc.has_readonly_proof.return_value = False
        self.assertEqual(screenshot_decision(self.ctx, self.policy), "uncertain")
        self.pc.run_agent.assert_not_called()

    def test_evidence_and_head_change(self):
        self.pc.branch_head.side_effect = [self.head, "a" * 40]
        self.assertEqual(screenshot_decision(self.ctx, self.policy), "head_moved")
        self.pc.branch_head.side_effect = None
        (self.verdict.parent / "shots/view.png").write_bytes(b"another screenshot")
        self.assertEqual(screenshot_decision(self.ctx, self.policy), "uncertain")
        self.assertEqual(self.pc.run_agent.call_count, 1)


if __name__ == "__main__":
    unittest.main()
