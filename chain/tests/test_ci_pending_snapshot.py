"""Keep a pending CI snapshot parked even if a second read races with completion."""
import pathlib
import sys
import unittest
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
import chain_steps  # noqa: E402

HEAD = "a" * 40


class PendingSnapshotTest(unittest.TestCase):
    def pc(self, writes):
        return SimpleNamespace(
            DRY=False,
            branch_head=lambda _info: HEAD,
            pr_info=lambda _pr: {"headRefOid": HEAD},
            ci_landing_status=lambda _pr, _head: ("pending", ["required-check"]),
            ci_pending=lambda _pr, _head: False,
            set_state=lambda _pr, **fields: writes.append(fields),
            time=SimpleNamespace(time=lambda: 1),
        )

    def test_review_stays_parked_when_a_second_ci_read_would_settle(self):
        writes = []
        ctx = SimpleNamespace(pc=self.pc(writes), pr=1, st0={}, counts={"rounds": 1}, prev_key="k", why="")
        self.assertEqual(chain_steps.ci_pending_review(ctx, {}), "pending")
        self.assertEqual(writes[-1]["ci_wait"], "review")

    def test_landing_stays_parked_when_a_second_ci_read_would_settle(self):
        writes = []
        ctx = SimpleNamespace(pc=self.pc(writes), pr=1, head=HEAD, reviewer="reviewer", why="")
        self.assertEqual(chain_steps.ci_pending_land(ctx, {}), "pending")
        self.assertEqual(writes[-1]["gate_head"], HEAD)


if __name__ == "__main__":
    unittest.main()
