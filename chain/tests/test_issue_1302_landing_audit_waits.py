"""The audit after a landing fix starts only when the required checks of the new head have ended (#1302)."""
import json
import sys
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
import chain_steps  # noqa: E402

AUDITED, FIXED, NEWER = "a" * 40, "b" * 40, "c" * 40


class LandingAuditWaits(unittest.TestCase):
    def cover(self, ci, *, only_main=False, covered=FIXED):
        """One pass of the step for an approved pull request whose head moved; returns (outcome, calls in order, saved, ctx)."""
        calls, saved = [], {}

        def wait_ci(_pr, head):
            calls.append(("wait", head))
            return ci

        def cover_moved_head(_pr, _a, _old, _tag, _first):
            calls.append(("audit", covered))
            return "PASS", Path("verdict.md"), covered, "audit"

        pc = SimpleNamespace(DRY=False, DRIFT_TRIES=3, main_only_move=lambda _old, _new: only_main, wait_ci=wait_ci,
                             cover_moved_head=cover_moved_head, log=lambda _text: None,
                             set_state=lambda _pr, **fields: saved.update(fields))
        ctx = SimpleNamespace(pc=pc, pr=1, a=SimpleNamespace(), head=AUDITED, cur=FIXED, first_head=AUDITED, approved={"x": 1},
                              counts=defaultdict(int, land_laps=1), why="")
        return chain_steps.agent_land_cover(ctx, {}), calls, saved, ctx

    def test_the_audit_starts_after_the_checks_ended(self):
        outcome, calls, _saved, _ctx = self.cover("GREEN")
        self.assertEqual((outcome, calls), ("pass", [("wait", FIXED), ("audit", FIXED)]))

    def test_a_red_check_is_no_work_for_an_audit(self):
        outcome, calls, saved, ctx = self.cover("RED ci/tests")
        self.assertEqual((outcome, calls), ("red", [("wait", FIXED)]))
        self.assertEqual(saved["head"], FIXED)
        self.assertIn("ci/tests", ctx.why)

    def test_a_check_that_never_ends_is_the_reason(self):
        outcome, calls, saved, ctx = self.cover("TIMEOUT")
        self.assertEqual((outcome, calls), ("timeout", [("wait", FIXED)]))
        self.assertEqual(saved["head"], FIXED)
        self.assertIn("required checks", ctx.why)

    def test_a_head_that_moved_again_goes_to_the_audit(self):
        outcome, calls, _saved, ctx = self.cover("HEAD-MOVED", covered=NEWER)
        self.assertEqual((outcome, calls), ("pass", [("wait", FIXED), ("audit", NEWER)]))
        self.assertEqual(ctx.head, NEWER)

    def test_a_merge_of_main_alone_does_not_wait(self):
        outcome, calls, _saved, _ctx = self.cover("TIMEOUT", only_main=True)
        self.assertEqual((outcome, calls), ("pass", [("audit", FIXED)]))

    def test_both_workflows_know_the_two_ends(self):
        for path in ("chain/flow.json", "docs/specs/github-coordination/proposed/workflow.json"):
            ends = json.loads((ROOT / path).read_text(encoding="utf-8"))["nodes"]["land_cover"]["next"]
            self.assertEqual((ends.get("red"), ends.get("timeout")), ("CI-RED", "CI-TIMEOUT"), path)


if __name__ == "__main__":
    unittest.main()
