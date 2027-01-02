"""#909: a pull request that is taken up again keeps its place until it has passed its own check."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared_authority import (
    GitPushRefStore,
    ResourceIdentity,
    ResourceKind,
    SharedAuthority,
)
from shared_capacity import reserve

SLUG = "sample/example"
WAITED, NEWCOMER = 41, 42


class KeepPlace(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        subprocess.run(["git", "init", "-q", "--bare", str(root / "origin")], check=True, capture_output=True)
        subprocess.run(["git", "clone", "-q", str(root / "origin"), str(root / "host")], check=True, capture_output=True)
        self.now = 1_000_000_000
        self.authority = SharedAuthority(
            GitPushRefStore(root / "host"), verify_delay_seconds=0, heartbeat_interval_seconds=900, utc_ms_clock=lambda: self.now)
        first = self.claim(WAITED, "first")
        self.assertTrue(self.reserve(first))  # the only place
        parked = self.authority.park(
            first.record.resource, first.record.generation, first.record.run_id,
            reason="checks still running", wake_condition="status:WAITING-CI")
        self.again = self.authority.acquire(
            parked.record.resource, "host", "again", expected_oid=parked.oid, wake_condition_satisfied=True)
        self.newcomer = self.claim(NEWCOMER, "newcomer")

    def claim(self, number, run):
        return self.authority.acquire(ResourceIdentity(SLUG, ResourceKind.PR, number), "host", run)

    def reserve(self, snapshot):
        return reserve(self.authority, snapshot, max_focus=1, max_open_prs=40, open_pr_count=lambda: {WAITED, NEWCOMER})

    def test_a_newcomer_does_not_get_the_place_between_claim_and_check(self):
        self.assertFalse(self.reserve(self.newcomer))
        self.assertTrue(self.reserve(self.again), "it takes over its own place under the new generation")
        self.assertFalse(self.reserve(self.newcomer))

    def test_a_released_claim_gives_the_place_back(self):
        record = self.again.record
        self.authority.release(record.resource, record.generation, record.run_id)
        self.assertTrue(self.reserve(self.newcomer))

    def test_a_job_that_dies_before_its_check_holds_no_place(self):
        self.now += 900_001  # one heartbeat interval without a sign of life
        self.assertTrue(self.reserve(self.newcomer))

    def test_a_job_at_one_full_heartbeat_interval_holds_no_place(self):
        self.now += 900_000  # exactly one heartbeat interval without a sign of life
        self.assertTrue(self.reserve(self.newcomer))

    def test_a_future_heartbeat_does_not_hold_a_place_past_expiry(self):
        self.now -= 900_001  # a reserving host clock behind the stored heartbeat
        self.assertTrue(self.reserve(self.newcomer))


if __name__ == "__main__":
    unittest.main()
