"""The landing fixer starts at the head the landing audit judged (#652)."""
import json
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
import chain_steps  # noqa: E402

FOLDED, AUDITED = "b" * 40, "c" * 40


class LandingFixerHeadTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.state = Path(scratch.name) / "STATE.json"
        self.state.write_text("{}", encoding="utf-8")
        self.fixed_at = []

        def set_state(_pr, **fields):
            self.state.write_text(json.dumps({**json.loads(self.state.read_text(encoding="utf-8")), **fields}), encoding="utf-8")

        def fix(_pr, _round, _model, _verdict, head, _last):
            self.fixed_at.append(head)
            return None, "fixer made no commit"

        # main moved again during the audit: cover_moved_head judged a newer head than the one land_try saw
        self.ctx = SimpleNamespace(
            pc=SimpleNamespace(DRY=False, DRIFT_TRIES=3, LAND_FIX_CAP=2, state_path=lambda _pr: self.state, set_state=set_state, fix=fix,
                               main_only_move=lambda _old, _new: False, wait_ci=lambda _pr, _head: "GREEN",
                               cover_moved_head=lambda *_args: ("FAIL", Path("verdict.md"), AUDITED, "audit"),
                               log=lambda *_args: None, ledger=lambda **_fields: None),
            pr=1, a=SimpleNamespace(fix_model="fixture-model"), counts=defaultdict(int, land_laps=1),
            head="a" * 40, first_head="a" * 40, cur=FOLDED, approved={"gate_head": "a" * 40})

    def test_failed_audit_hands_its_own_head_to_the_landing_fixer(self):
        self.assertEqual(chain_steps.agent_land_cover(self.ctx, {}), "fail_approved")
        chain_steps.agent_land_fix(self.ctx, {})
        self.assertEqual(self.fixed_at, [AUDITED])
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual((state["head"], state["land_fixes"]), (AUDITED, {AUDITED: 1}))

    def test_failed_audit_without_approval_parks_at_its_own_head(self):
        self.ctx.approved = None
        self.assertEqual(chain_steps.agent_land_cover(self.ctx, {}), "fail")
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["head"], AUDITED)


if __name__ == "__main__":
    unittest.main()
