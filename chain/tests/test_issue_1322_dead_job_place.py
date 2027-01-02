"""#1322: a job that died keeps no place, even when no pass ever looks at its number again."""
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_issue_728_place_log as places
from shared_authority import (
    GITHUB_RESET_SECONDS,
    GitPushRefStore,
    ResourceIdentity,
    ResourceKind,
    SharedAuthority,
)
from shared_capacity import open_pr_places_taken, reserve

SLUG = "sample/example"
DEAD, NEXT = 41, 42
TAKEOVER_MS = (900 * 3 + GITHUB_RESET_SECONDS) * 1000  # three missed heartbeats, plus one hourly pause by GitHub


class DeadJobPlace(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        subprocess.run(["git", "init", "-q", "--bare", str(root / "origin")], check=True, capture_output=True)
        subprocess.run(["git", "clone", "-q", str(root / "origin"), str(root / "host")], check=True, capture_output=True)
        self.now = 1_000_000_000
        self.authority = SharedAuthority(
            GitPushRefStore(root / "host"), verify_delay_seconds=0, heartbeat_interval_seconds=900,
            missed_heartbeat_count=3, utc_ms_clock=lambda: self.now)

    def claim(self, number, kind=ResourceKind.ISSUE):
        return self.authority.acquire(ResourceIdentity(SLUG, kind, number), "host", f"run-{number}")

    def reserve(self, snapshot, *, focus=-1, open_prs=(), limit=1, report=None):
        return reserve(self.authority, snapshot, max_focus=focus, max_open_prs=limit,
                       open_pr_count=lambda: set(open_prs), report=report)

    def taken(self):
        return open_pr_places_taken(self.authority, SLUG, max_open_prs=1, open_prs=set())

    def test_a_dead_issue_build_does_not_count_as_an_open_pull_request(self):
        self.assertTrue(self.reserve(self.claim(DEAD)))
        self.assertEqual(self.taken(), 1)
        self.now += TAKEOVER_MS + 1
        report = {}
        self.assertIsNone(self.taken())
        self.assertTrue(self.reserve(self.claim(NEXT), report=report))
        self.assertEqual(report["silent"], [("issue", DEAD)])
        self.assertEqual([number for _, number, _ in report["holders"]], [NEXT])

    def test_a_dead_pull_request_job_gives_its_working_place_to_the_next_one(self):
        both = (DEAD, NEXT)
        self.assertTrue(self.reserve(self.claim(DEAD, ResourceKind.PR), focus=1, open_prs=both, limit=40))
        self.now += TAKEOVER_MS + 1
        self.assertTrue(self.reserve(self.claim(NEXT, ResourceKind.PR), focus=1, open_prs=both, limit=40))

    def test_an_unconfirmed_write_of_a_dead_job_keeps_no_place(self):
        dead = self.claim(DEAD)
        self.assertTrue(self.reserve(dead))
        dead = self.authority.read(dead.record.resource)
        self.authority.begin_effect(dead, "create", "github-pr-create", {"repository": SLUG})
        self.now += TAKEOVER_MS + 1
        self.assertIsNone(self.taken())
        self.assertTrue(self.reserve(self.claim(NEXT)))

    def test_a_slow_job_keeps_its_place_until_a_takeover_is_due(self):
        self.assertTrue(self.reserve(self.claim(DEAD)))
        self.now += TAKEOVER_MS
        self.assertEqual(self.taken(), 1)
        self.assertFalse(self.reserve(self.claim(NEXT)))

    def test_a_job_that_was_only_cut_off_counts_again_with_its_next_heartbeat(self):
        dead = self.claim(DEAD)
        self.assertTrue(self.reserve(dead))
        self.now += TAKEOVER_MS + 1
        following = self.claim(NEXT)
        self.assertTrue(self.reserve(following))
        self.authority.release(following.record.resource, following.record.generation, following.record.run_id)
        self.assertIsNone(self.taken())
        self.authority.heartbeat(dead.record.resource, dead.record.generation, dead.record.run_id)
        self.assertEqual(self.taken(), 1)

    def test_a_heartbeat_during_the_reservation_scan_keeps_the_place(self):
        dead = self.claim(DEAD)
        self.assertTrue(self.reserve(dead, focus=1))
        self.now += TAKEOVER_MS + 1
        newcomer = self.claim(NEXT)
        original_read = self.authority.read
        raced = False

        def read(resource):
            nonlocal raced
            snapshot = original_read(resource)
            if resource == dead.record.resource and not raced:
                raced = True
                self.authority.read = original_read
                self.authority.heartbeat(resource, dead.record.generation, dead.record.run_id)
                self.authority.read = read
            return snapshot

        self.authority.read = read
        self.assertFalse(self.reserve(newcomer, focus=1))

    def test_a_heartbeat_before_capacity_commit_keeps_the_place(self):
        dead = self.claim(DEAD)
        self.assertTrue(self.reserve(dead, focus=1))
        self.now += TAKEOVER_MS + 1
        newcomer = self.claim(NEXT)
        original = self.authority.store.compare_and_swap
        raced = False

        def heartbeat_before_cas(updates):
            nonlocal raced
            if "refs/heads/pr-chain-state/capacity" in updates and not raced:
                raced = True
                self.authority.store.compare_and_swap = original
                self.authority.heartbeat(dead.record.resource, dead.record.generation, dead.record.run_id)
                self.authority.store.compare_and_swap = heartbeat_before_cas
            return original(updates)

        self.authority.store.compare_and_swap = heartbeat_before_cas
        self.assertFalse(self.reserve(newcomer, focus=1))


class DeadJobLog(places.Case):
    def test_the_place_log_says_why_the_place_is_free(self):
        dead = places.claim(1)
        dead.record = replace(dead.record, heartbeat_at_utc_ms=-TAKEOVER_MS - 1)
        self.assertIs(places.VerifyTests.verify(self, [dead], 1), True)
        gone, took = self.lines()
        self.assertIn("PR #1 | gave its place back | its job has shown no sign of life since before a takeover was due", gone)
        self.assertIn("PR #9 | took a place", took)


if __name__ == "__main__":
    unittest.main()
