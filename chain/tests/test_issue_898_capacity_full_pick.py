"""At the open-PR limit a free slot takes a pull request, not an issue it can never place (#898)."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps
import test_shared_intake
from shared_authority import ClaimLifecycle, ResourceIdentity, ResourceKind


class CapacityFullPickTest(unittest.TestCase):
    add_issue = test_shared_intake.SharedIntakeTest.add_issue
    add_pr = test_shared_intake.SharedIntakeTest.add_pr
    get_issue = test_shared_intake.SharedIntakeTest.get_issue
    issue_dependency_counts = test_shared_intake.SharedIntakeTest.issue_dependency_counts
    issue_details = test_shared_intake.SharedIntakeTest.issue_details
    issue_edit = test_shared_intake.SharedIntakeTest.issue_edit
    handoff_parked_issue = test_shared_intake.SharedIntakeTest.handoff_parked_issue

    def setUp(self):
        test_shared_intake.SharedIntakeTest.setUp(self)
        self.pc.LIM = {"max_open_prs": 2}
        self.authority.store.read_ref.return_value = None
        self.authority.heartbeat_interval_seconds, self.authority.missed_heartbeat_count = 900, 3
        self.authority._utc_ms_clock.return_value = 1_000

    def open_prs(self, count):
        for number in range(1, count + 1):
            self.add_pr(number, "low")

    def test_urgent_issue_does_not_take_the_slot_at_the_limit(self):
        self.open_prs(2)
        self.add_issue(671, "ready", "high")

        selected = shared_steps._choose(self.ctx)

        self.assertEqual((selected["kind"], selected["number"]), ("pr", 1))
        self.assertTrue(any("2 of 2" in line for line in self.logs), self.logs)

    def test_no_new_issue_at_the_limit_when_no_pr_is_free(self):
        self.pc.LIM = {"max_open_prs": 0}
        self.add_issue(671, "ready")

        self.assertIsNone(shared_steps._choose(self.ctx))

    def test_urgent_issue_is_chosen_below_the_limit(self):
        self.open_prs(1)
        self.add_issue(671, "ready", "high")

        self.assertEqual(shared_steps._choose(self.ctx)["number"], 671)

    def test_unlimited_setting_never_holds_issues(self):
        self.pc.LIM = {"max_open_prs": -1}
        self.open_prs(3)
        self.add_issue(671, "ready", "high")

        self.assertEqual(shared_steps._choose(self.ctx)["number"], 671)

    def test_an_issue_being_built_elsewhere_holds_the_last_place(self):
        self.open_prs(1)
        self.add_issue(671, "ready", "high")
        other = ResourceIdentity(self.pc.REPO, ResourceKind.ISSUE, 500)
        self.claims[other] = SimpleNamespace(record=SimpleNamespace(
            generation=3, lifecycle=ClaimLifecycle.WORKING, wake_condition=None, pending_effect=None,
            heartbeat_at_utc_ms=1_000))
        self.authority.store.read_ref.return_value = "a" * 40
        self.authority.store.read_json.return_value = {
            "repository": self.pc.REPO, "slots": [{"resource": other.to_dict(), "generation": 3}]}

        self.assertEqual(shared_steps._choose(self.ctx)["kind"], "pr")

    def test_handoff_retry_is_still_chosen_at_the_limit(self):
        _parked, remote = self.handoff_parked_issue()
        self.add_pr(6, "high", links=[34])
        self.add_issue(34, "ready")
        self.pc.LIM = {"max_open_prs": 1}

        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            selected = shared_steps._choose(self.ctx)

        self.assertEqual(selected["number"], 34)
        self.assertTrue(selected["handoff_retry"])


if __name__ == "__main__":
    unittest.main()
