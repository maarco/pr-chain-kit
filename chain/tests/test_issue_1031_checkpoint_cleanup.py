"""#1031: remove stale shared checkpoint refs without losing live checkpoints."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_checkpoint
from shared_authority import (
    ClaimLifecycle,
    ClaimRecord,
    GitPushRefStore,
    ResourceIdentity,
    ResourceKind,
    SharedAuthority,
)

NOW = 2_000_000_000_000
DAY_MS = 24 * 60 * 60 * 1000
OLD = NOW - DAY_MS - 1


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def make_remote(root: Path) -> tuple[Path, Path]:
    remote = root / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    repo = root / "checkout"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    git(repo, "config", "user.name", "test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
    git(repo, "add", "tracked.txt")
    git(repo, "commit", "-m", "base")
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "origin", "main")
    return remote, repo


class CheckpointCleanup(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        _remote, self.repo = make_remote(self.root)
        self.store = GitPushRefStore(self.repo)
        self.authority = SharedAuthority(self.store, verify_delay_seconds=0)
        self.base_oid = git(self.repo, "rev-parse", "HEAD")
        self.states = {}
        self.unreadable_states = set()
        self.unreadable_claims = set()

    def tearDown(self):
        self.temporary.cleanup()

    @staticmethod
    def key(kind, number):
        return kind.value, number

    def ref(self, kind, number, generation="old", run_id="run"):
        return (
            f"refs/heads/pr-chain-staging/{kind.value}-{number}/"
            f"{generation}/{run_id}"
        )

    def resource(self, kind, number):
        return ResourceIdentity("example/project", kind, number)

    def add_branch(self, ref, oid=None):
        self.store.compare_and_swap({ref: (None, oid or self.base_oid)})

    def add_claim(
        self,
        kind,
        number,
        *,
        checkpoint_ref=None,
        lifecycle=ClaimLifecycle.WAITING,
        last_life=OLD,
        pending_effect=None,
        handoff_status=None,
        state="OPEN",
    ):
        resource = self.resource(kind, number)
        branch_ref = checkpoint_ref or self.ref(kind, number)
        self.add_branch(branch_ref)
        record = ClaimRecord(
            resource=resource,
            claim_id_utc_ms=last_life,
            generation="current-generation",
            run_id="current-run",
            environment_id="test",
            lifecycle=lifecycle,
            heartbeat_at_utc_ms=last_life,
            checkpoint_ref=branch_ref,
            checkpoint_oid=self.base_oid,
            checkpoint_operation_id="checkpoint-operation",
            pending_effect=pending_effect,
            handoff_status=handoff_status,
            operation_id="seed",
        )
        oid = self.store.write_record(record)
        self.store.compare_and_swap({resource.ref: (None, oid)})
        self.states[self.key(kind, number)] = state
        return resource, branch_ref, oid

    def read_state(self, resource):
        key = self.key(resource.kind, resource.number)
        if key in self.unreadable_states:
            raise TimeoutError("state unavailable")
        return self.states.get(key)

    def clean(self):
        logs = []
        read = self.authority.read

        def read_claim(resource):
            if resource.ref in self.unreadable_claims:
                raise TimeoutError("claim unavailable")
            return read(resource)

        with patch.object(self.authority, "read", side_effect=read_claim):
            result = shared_checkpoint.cleanup_stale_checkpoints(
                self.authority,
                self.read_state,
                now_utc_ms=NOW,
                log=logs.append,
            )
        return result, logs

    def test_closed_pr_and_issue_delete_old_checkpoint_refs_but_keep_claim_refs(self):
        pr, pr_ref, _ = self.add_claim(ResourceKind.PR, 31, state="CLOSED")
        issue, issue_ref, _ = self.add_claim(ResourceKind.ISSUE, 32, state="CLOSED")

        result, logs = self.clean()

        self.assertEqual(self.store.read_ref(pr_ref), None)
        self.assertEqual(self.store.read_ref(issue_ref), None)
        self.assertIsNotNone(self.store.read_ref(pr.ref))
        self.assertIsNotNone(self.store.read_ref(issue.ref))
        self.assertIn("removed=2", logs[0])
        self.assertIn("stayed=0", logs[0])
        self.assertEqual(result, (2, 0))

    def test_open_pr_keeps_the_named_checkpoint_and_deletes_a_replaced_one(self):
        resource = self.resource(ResourceKind.PR, 41)
        current_ref = self.ref(ResourceKind.PR, 41, "current", "current-run")
        stale_ref = self.ref(ResourceKind.PR, 41, "old", "old-run")
        self.add_branch(stale_ref)
        self.add_claim(
            ResourceKind.PR,
            41,
            checkpoint_ref=current_ref,
            state="OPEN",
        )

        self.clean()

        self.assertIsNone(self.store.read_ref(stale_ref))
        self.assertEqual(self.store.read_ref(current_ref), self.base_oid)
        self.assertIsNotNone(self.store.read_ref(resource.ref))

    def test_active_pending_and_recent_claims_keep_closed_checkpoint_refs(self):
        cases = (
            (51, ClaimLifecycle.CLAIMED, OLD, None, None),
            (52, ClaimLifecycle.WORKING, OLD, None, None),
            (53, ClaimLifecycle.TRANSFERRING, OLD, None, None),
            (54, ClaimLifecycle.WAITING, OLD, {"operation_id": "pending"}, None),
            (55, ClaimLifecycle.WAITING, OLD, None, "pending"),
            (56, ClaimLifecycle.WAITING, NOW - DAY_MS, None, None),
        )
        refs = []
        for number, lifecycle, last_life, pending, handoff in cases:
            _resource, ref, _ = self.add_claim(
                ResourceKind.PR,
                number,
                lifecycle=lifecycle,
                last_life=last_life,
                pending_effect=pending,
                handoff_status=handoff,
                state="CLOSED",
            )
            refs.append(ref)

        self.clean()

        self.assertTrue(all(self.store.read_ref(ref) == self.base_oid for ref in refs))

    def test_unreadable_claim_state_and_missing_claim_are_preserved(self):
        _resource, unreadable_claim_ref, _ = self.add_claim(
            ResourceKind.PR, 61, state="CLOSED"
        )
        _resource, unreadable_state_ref, _ = self.add_claim(
            ResourceKind.PR, 62, state="CLOSED"
        )
        missing_claim_ref = self.ref(ResourceKind.PR, 63)
        self.add_branch(missing_claim_ref)
        self.states[self.key(ResourceKind.PR, 63)] = "CLOSED"
        self.unreadable_claims.add(self.resource(ResourceKind.PR, 61).ref)
        self.unreadable_states.add(self.key(ResourceKind.PR, 62))

        self.clean()

        for ref in (unreadable_claim_ref, unreadable_state_ref, missing_claim_ref):
            self.assertEqual(self.store.read_ref(ref), self.base_oid)

    def test_branch_moved_after_listing_stays_while_other_candidate_is_removed(self):
        moved_resource, moved_ref, _ = self.add_claim(
            ResourceKind.PR, 71, state="CLOSED"
        )
        _other, other_ref, _ = self.add_claim(ResourceKind.PR, 72, state="CLOSED")
        (self.repo / "tracked.txt").write_text("moved\n", encoding="utf-8")
        git(self.repo, "commit", "-am", "move checkpoint branch")
        moved_oid = git(self.repo, "rev-parse", "HEAD")
        original_delete = self.store.delete_checkpoint_refs

        def move_then_delete(expected):
            self.store.compare_and_swap({moved_ref: (expected[moved_ref], moved_oid)})
            return original_delete(expected)

        with patch.object(self.store, "delete_checkpoint_refs", side_effect=move_then_delete):
            self.clean()

        self.assertEqual(self.store.read_ref(moved_ref), moved_oid)
        self.assertIsNone(self.store.read_ref(other_ref))
        self.assertIsNotNone(self.store.read_ref(moved_resource.ref))

    def test_one_pass_deletes_at_most_fifty_in_one_push(self):
        refs = [
            self.add_claim(ResourceKind.PR, 100 + number, state="CLOSED")[1]
            for number in range(55)
        ]
        original_delete = self.store.delete_checkpoint_refs

        with patch.object(
            self.store, "delete_checkpoint_refs", wraps=original_delete
        ) as delete:
            result, logs = self.clean()

        self.assertEqual(delete.call_count, 1)
        self.assertEqual(result, (50, 5))
        self.assertIn("removed=50", logs[0])
        self.assertIn("stayed=5", logs[0])
        self.assertEqual(sum(self.store.read_ref(ref) is not None for ref in refs), 5)

    def test_reopened_closed_pr_reacquires_without_its_deleted_checkpoint(self):
        resource, checkpoint_ref, claim_oid = self.add_claim(
            ResourceKind.PR,
            81,
            lifecycle=ClaimLifecycle.RELEASED,
            state="CLOSED",
        )

        self.clean()
        reopened = self.authority.acquire(
            resource,
            "new-host",
            "new-run",
            expected_oid=claim_oid,
            allow_released=True,
        )

        self.assertIsNone(self.store.read_ref(checkpoint_ref))
        self.assertIsNone(reopened.record.checkpoint_ref)
        self.assertIsNone(reopened.record.checkpoint_oid)
        self.assertIsNone(reopened.record.checkpoint_operation_id)

    def test_reopened_claim_reacquired_after_validation_keeps_checkpoint(self):
        resource, checkpoint_ref, claim_oid = self.add_claim(
            ResourceKind.PR,
            82,
            lifecycle=ClaimLifecycle.RELEASED,
            state="CLOSED",
        )
        original_delete = self.store.delete_checkpoint_refs
        active = []

        def reopen_then_delete(expected):
            self.states[self.key(ResourceKind.PR, 82)] = "OPEN"
            active.append(
                self.authority.acquire(
                    resource,
                    "new-host",
                    "new-run",
                    expected_oid=claim_oid,
                    allow_released=True,
                )
            )
            return original_delete(expected)

        with patch.object(
            self.store, "delete_checkpoint_refs", side_effect=reopen_then_delete
        ):
            self.clean()

        self.assertEqual(active[0].record.lifecycle, ClaimLifecycle.CLAIMED)
        self.assertEqual(active[0].record.checkpoint_ref, checkpoint_ref)
        self.assertEqual(self.store.read_ref(checkpoint_ref), self.base_oid)

    def test_cleanup_reads_branch_listing_once_and_logs_once(self):
        self.add_claim(ResourceKind.PR, 91, state="CLOSED")
        list_refs = getattr(self.store, "list_checkpoint_refs", None)
        self.assertTrue(callable(list_refs), "checkpoint cleanup needs one bulk ref listing")

        with patch.object(self.store, "list_checkpoint_refs", wraps=list_refs) as listing:
            _result, logs = self.clean()

        self.assertEqual(listing.call_count, 1)
        self.assertEqual(len(logs), 1)

    def test_unreadable_claim_is_skipped_without_reading_its_state(self):
        resource, _ref, _ = self.add_claim(ResourceKind.PR, 101, state="CLOSED")
        calls = []
        self.unreadable_claims.add(resource.ref)
        self.read_state = lambda item: calls.append(item) or "CLOSED"

        self.clean()

        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
