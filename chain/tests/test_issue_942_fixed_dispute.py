"""#942: a FIXED report with no commit must preserve an all-findings dispute."""
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
chain_steps = importlib.import_module("chain_steps")
fixture_config = importlib.import_module("fixture_config")

PR = 942
FINDING = "- P3 commit-order:0 - the old commits are in the wrong order"
EVIDENCE = "review.md says existing commit order is a P3 note; commits abc and def predate this review"


class FixedDispute(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="issue942-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(self.root / "work"))
        loader = importlib.machinery.SourceFileLoader("pc942", str(ROOT / "bin/pr-chain"))
        self.pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(self.pc)

        self.wt = self.root / "wt"
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        (self.wt / "app.py").write_text("value = 1\n", encoding="utf-8")
        self.git("add", "app.py")
        self.git("commit", "-qm", "base")
        self.head = self.git("rev-parse", "HEAD")

        self.report_dir = self.root / "report"
        self.report_dir.mkdir()
        self.verdict = self.root / "verdict.md"
        self.verdict.write_text(f"FAIL\nhead {self.head}\nFindings:\n{FINDING}\n", encoding="utf-8")
        self.pc.wt_for = lambda _directory: self.wt
        self.pc.drop_wt = lambda _worktree: None
        self.pc.ledger = lambda **_row: None
        self.pc.log = lambda *_args: None
        self.pc.set_state = lambda *_args, **_kwargs: None
        self.pc.pr_info = lambda _pr: {"state": "OPEN", "isCrossRepository": False, "headRefName": "topic"}
        self.pc.branch_head = lambda _info: self.head

    def git(self, *args):
        self.wt.mkdir(parents=True, exist_ok=True)
        return subprocess.run(["git", "-C", str(self.wt), *args], check=True, capture_output=True,
                              text=True).stdout.strip()

    def fixer_context(self):
        return SimpleNamespace(pc=self.pc, pr=PR, counts={"rounds": 1, "audits": 0}, a=SimpleNamespace(fix_model="stub"),
                               vp=self.verdict, head=self.head, fixed_in=None, src="gate audit", red_bad=None,
                               extra="", last_fix="the last fixer pushed nothing", why="")

    def test_all_disputed_findings_route_to_a_review_with_the_evidence(self):
        self.report_dir.joinpath("fix-report.md").write_text(
            f"Finding: {FINDING}\nTriage: DISPUTED\nEvidence: {EVIDENCE}\nFIXED\n", encoding="utf-8")
        result = self.pc.fix(PR, 1, "stub", self.verdict, self.head, None, done_in=self.report_dir)
        self.assertEqual(result[0], "DISPUTE")
        self.assertIn(EVIDENCE, result[1])
        self.pc.fix = lambda *_args, **_kwargs: result
        ctx = self.fixer_context()

        self.assertEqual(chain_steps.agent_fix(ctx, {"role": "fix"}), "disputed")
        self.assertIn(EVIDENCE, ctx.extra)

        received = []
        self.pc.review = lambda *_args, extra="", **_kwargs: (received.append(extra), ("PASS", self.verdict, self.head))[1]
        ctx.a = SimpleNamespace(review_model="stub", gate_model="stub", no_post=True, no_gate=False)
        ctx.class_note = ""
        ctx.covered = False
        ctx.first_head = self.head
        self.assertEqual(chain_steps.agent_review(ctx, {"role": "review"}), "pass")
        self.assertIn(EVIDENCE, received[0])
        self.pc.file_followups = lambda *_args: None
        self.assertEqual(chain_steps.after_pass(ctx, {}), "audit")

        audits = []
        self.pc.audit_current = lambda *_args: (audits.append(True), ("PASS", self.verdict, self.head))[1]
        self.assertEqual(chain_steps.agent_audit(ctx, {"role": "gate"}), "pass")
        self.assertEqual(audits, [True])

    def test_fixed_without_a_dispute_still_reports_no_commit(self):
        self.report_dir.joinpath("fix-report.md").write_text("The finding is fixed.\nFIXED\n", encoding="utf-8")
        result = self.pc.fix(PR, 1, "stub", self.verdict, self.head, None, done_in=self.report_dir)
        self.assertEqual(result, (None, "fixer made no commit"))
        self.pc.fix = lambda *_args, **_kwargs: result
        ctx = self.fixer_context()

        self.assertEqual(chain_steps.agent_fix(ctx, {"role": "fix"}), "nothing")
        self.assertIn("fixer made no commit", ctx.why)

    def test_follow_up_items_are_not_counted_as_findings(self):
        self.verdict.write_text(
            f"FAIL\nFindings:\n{FINDING}\nFollow-up:\n- P2 unrelated:0 - separate issue\n",
            encoding="utf-8",
        )
        self.report_dir.joinpath("fix-report.md").write_text(
            f"Finding: {FINDING}\nTriage: DISPUTED\nEvidence: {EVIDENCE}\nFIXED\n", encoding="utf-8"
        )

        result = self.pc.fix(PR, 1, "stub", self.verdict, self.head, None, done_in=self.report_dir)

        self.assertEqual(result[0], "DISPUTE")
        self.assertIn(EVIDENCE, result[1])

    def test_long_report_keeps_disputed_evidence_for_review(self):
        finding = "- P3 large-report:0 - existing commit order cannot be changed"
        self.verdict.write_text(f"FAIL\nhead {self.head}\nFindings:\n{finding}\n", encoding="utf-8")
        self.report_dir.joinpath("fix-report.md").write_text(
            f"Finding: {finding}\nTriage: DISPUTED\nEvidence: {EVIDENCE}\nChecks:\n"
            + "x" * 4000 + "\nFIXED\n",
            encoding="utf-8",
        )

        result = self.pc.fix(PR, 1, "stub", self.verdict, self.head, None, done_in=self.report_dir)

        self.assertEqual(result[0], "DISPUTE")
        self.assertIn(EVIDENCE, result[1])

    def test_long_dispute_status_keeps_per_finding_evidence(self):
        finding = "- P3 large-report:0 - existing commit order cannot be changed"
        self.verdict.write_text(f"FAIL\nhead {self.head}\nFindings:\n{finding}\n", encoding="utf-8")
        report = f"Finding: {finding}\nTriage: DISPUTED\nEvidence: {EVIDENCE}\nChecks:\n"
        self.report_dir.joinpath("fix-report.md").write_text(report + "x" * 4000 + "\nDISPUTE\n", encoding="utf-8")

        result = self.pc.fix(PR, 1, "stub", self.verdict, self.head, None, done_in=self.report_dir)

        self.assertEqual(result[0], "DISPUTE")
        self.assertIn(EVIDENCE, result[1])


if __name__ == "__main__":
    unittest.main()
