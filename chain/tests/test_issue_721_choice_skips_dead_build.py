"""An issue build whose job is dead takes no open-PR place when the next target is chosen (#721)."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps
import test_shared_intake
from shared_authority import ClaimLifecycle, ResourceIdentity, ResourceKind

NOW_MS = 10_000_000


class ChoiceSkipsDeadBuildTest(unittest.TestCase):
    add_issue = test_shared_intake.SharedIntakeTest.add_issue
    add_pr = test_shared_intake.SharedIntakeTest.add_pr
    get_issue = test_shared_intake.SharedIntakeTest.get_issue
    issue_dependency_counts = test_shared_intake.SharedIntakeTest.issue_dependency_counts
    issue_details = test_shared_intake.SharedIntakeTest.issue_details
    issue_edit = test_shared_intake.SharedIntakeTest.issue_edit

    def setUp(self):
        test_shared_intake.SharedIntakeTest.setUp(self)
        self.pc.LIM = {"max_open_prs": 2}
        self.authority._utc_ms_clock.return_value = NOW_MS
        self.authority.heartbeat_interval_seconds = 900.0
        self.authority.missed_heartbeat_count = 3
        self.add_pr(1, "low")
        self.add_issue(671, "ready", "high")

    def choose_with_build(self, *, silent_ms, pending_effect=None):
        other = ResourceIdentity(self.pc.REPO, ResourceKind.ISSUE, 500)
        self.claims[other] = SimpleNamespace(record=SimpleNamespace(
            generation=3, lifecycle=ClaimLifecycle.WORKING, wake_condition=None, pending_effect=pending_effect,
            heartbeat_at_utc_ms=NOW_MS - silent_ms))
        self.authority.store.read_ref.return_value = "a" * 40
        self.authority.store.read_json.return_value = {
            "repository": self.pc.REPO, "slots": [{"resource": other.to_dict(), "generation": 3}]}
        return shared_steps._choose(self.ctx)

    def test_a_live_build_holds_the_last_place(self):
        self.assertEqual(self.choose_with_build(silent_ms=60_000)["kind"], "pr")

    def test_a_dead_build_does_not_hold_the_last_place(self):
        self.assertEqual(self.choose_with_build(silent_ms=2_700_001)["number"], 671)

    def test_a_dead_build_with_an_unconfirmed_change_still_holds_it(self):
        chosen = self.choose_with_build(silent_ms=2_700_001, pending_effect={"kind": "github-timeline"})
        self.assertEqual(chosen["kind"], "pr")


if __name__ == "__main__":
    unittest.main()
