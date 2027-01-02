"""#923: a pull request on the hold list that only waits for its checks takes no place."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_capacity
import shared_steps
from shared_authority import (
    GitPushRefStore,
    ResourceIdentity,
    ResourceKind,
    SharedAuthority,
)


class HeldPlace(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.work = Path(scratch.name)
        subprocess.run(["git", "init", "-q", "--bare", str(self.work / "origin")], check=True)
        subprocess.run(["git", "clone", "-q", str(self.work / "origin"), str(self.work / "host")],
                       check=True, capture_output=True)
        self.authority = SharedAuthority(GitPushRefStore(self.work / "host"), verify_delay_seconds=0)
        self.numbered, self.prefixes, self.unreadable = {}, {}, False
        self.logged = []

    def excluded(self):
        if self.unreadable:
            raise OSError("cannot read")
        return self.numbered

    def take(self, number):
        """One run asks for a place for PR `number`, with a limit of one place."""
        resource = ResourceIdentity("o/r", ResourceKind.PR, number)
        snapshot = self.authority.acquire(resource, "host", f"run-{number}")
        pc = NS(DRY=False, LIM={}, WORK=self.work, log=self.logged.append, excluded=self.excluded,
                excluded_branches=lambda: self.prefixes, is_our_author=lambda _login: True,
                set_shared_owner=lambda _owner: None)
        ctx = NS(pc=pc, why="", limits={"prs_at_once": 1, "max_open_prs": -1},
                 shared=NS(pr_snapshot=snapshot, pr_number=number, handoff=False, verification_delay=0,
                           authority=self.authority))
        rows = [{"number": n, "headRefName": f"feature/{n}", "author": {"login": "me"}} for n in (7, 8)]
        with patch.object(shared_steps, "_authority", return_value=self.authority), \
                patch.object(shared_steps, "_open_prs", return_value=rows), \
                patch.object(shared_steps, "_activate"):
            return shared_steps._verify(ctx, "pr", delay=False), snapshot

    def park_first(self):
        took, snapshot = self.take(7)
        self.assertIs(took, True)
        self.authority.park(snapshot.record.resource, snapshot.record.generation, snapshot.record.run_id,
                            reason="ci_pending", wake_condition="status:WAITING-CI")

    def test_waiting_pr_keeps_its_place_without_a_hold(self):
        self.park_first()
        self.assertEqual(self.take(8)[0], "capacity_full")

    def test_held_by_number_gives_the_place_and_says_why(self):
        self.park_first()
        self.numbered = {7: "owner holds it"}
        self.assertIs(self.take(8)[0], True)
        self.assertIn("PR #7 | gave its place back | it is on the hold list",
                      (self.work / "places.log").read_text())

    def test_held_by_branch_gives_the_place(self):
        self.park_first()
        self.prefixes = {"feature/7": "owned elsewhere"}
        self.assertIs(self.take(8)[0], True)

    def test_resume_skip_releases_held_waiting_place_without_changing_claim(self):
        self.park_first()
        self.numbered = {7: "owner holds it"}
        resource = ResourceIdentity("o/r", ResourceKind.PR, 7)
        saved = self.authority.read(resource).record
        pc = NS(REPO="o/r", WORK=self.work, RESUME_OWNED={"WAITING-CI"},
                CFG=NS(land_mode="pr", branch="main"), is_our_author=lambda _login: True,
                exclusion=lambda _number, _branch: "excluded", excluded=self.excluded,
                excluded_branches=lambda: self.prefixes, log=self.logged.append)
        ctx = NS(pc=pc, shared=NS(authority=self.authority), external_context={})
        rows = [{"number": 7, "headRefName": "feature/7", "baseRefName": "main", "author": {"login": "me"}}]
        with patch.object(shared_steps, "_authority", return_value=self.authority), \
                patch.object(shared_steps, "_open_prs", return_value=rows):
            self.assertEqual(shared_steps.remote_resume_candidates(ctx), [])
        current = self.authority.read(resource).record
        self.assertEqual(current.lifecycle, saved.lifecycle)
        self.assertEqual(current.wake_condition, saved.wake_condition)
        oid = self.authority.store.read_ref(shared_capacity.REF)
        registry = self.authority.store.read_json(oid, shared_capacity.FILE)
        self.assertFalse(any(slot["resource"]["number"] == 7 for slot in registry["slots"]))

    def test_unreadable_hold_list_counts_as_before(self):
        self.park_first()
        self.numbered, self.unreadable = {7: "owner holds it"}, True
        self.assertEqual(self.take(8)[0], "capacity_full")

    def test_held_pr_being_worked_on_keeps_its_place(self):
        self.assertIs(self.take(7)[0], True)
        self.numbered = {7: "owner holds it"}
        self.assertEqual(self.take(8)[0], "capacity_full")

    def test_held_pr_still_counts_toward_max_open_prs(self):
        self.park_first()
        self.numbered = {7: "owner holds it"}
        issue = self.authority.acquire(ResourceIdentity("o/r", ResourceKind.ISSUE, 9), "host", "run-9")
        self.assertFalse(shared_capacity.reserve(
            self.authority, issue, max_focus=4, max_open_prs=1,
            open_pr_count=lambda: {7}, held=lambda number: number in self.numbered,
        ))

    def test_removed_hold_allows_waiting_pr_to_reserve_again(self):
        self.park_first()
        resource = ResourceIdentity("o/r", ResourceKind.PR, 7)
        self.numbered = {7: "owner holds it"}
        saved = self.authority.read(resource)
        self.assertTrue(shared_capacity.release_held_ci_wait(self.authority, saved))
        self.numbered.clear()
        current = self.authority.read(resource)
        resumed = self.authority.acquire(resource, "host", "run-7-again", expected_oid=current.oid,
                                         wake_condition_satisfied=True)
        self.assertTrue(shared_capacity.reserve(
            self.authority, resumed, max_focus=1, max_open_prs=-1,
            open_pr_count=lambda: {7}, held=lambda number: number in self.numbered,
        ))
        oid = self.authority.store.read_ref(shared_capacity.REF)
        registry = self.authority.store.read_json(oid, shared_capacity.FILE)
        self.assertEqual(registry["slots"], [{
            "resource": resource.to_dict(), "generation": resumed.record.generation,
        }])


if __name__ == "__main__":
    unittest.main()
