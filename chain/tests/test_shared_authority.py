"""Git-backed ownership races and lifecycle checks using disposable repositories."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chain.shared_authority import (
    CLAIM_REF_PREFIX,
    ClaimConflict,
    ClaimLifecycle,
    GitPushRefStore,
    LostOwnership,
    PendingEffect,
    RefStoreError,
    ResourceIdentity,
    ResourceKind,
    SharedAuthority,
    checkpoint_ref_for,
    screenshot_ref_for,
)


class Clock:
    def __init__(self, value: float = 0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


class SharedAuthorityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.remote = self.root / "authority.git"
        self.seed = self.root / "seed"
        self.clone_a = self.root / "clone-a"
        self.clone_b = self.root / "clone-b"
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

        self.run_cmd("git", "init", "--bare", "--quiet", "--object-format=sha1", str(self.remote))
        self.seed.mkdir()
        self.run_cmd("git", "init", "--quiet", "-b", "main", str(self.seed))
        self.git(self.seed, "config", "user.name", "Authority test")
        self.git(self.seed, "config", "user.email", "test@example.invalid")
        (self.seed / "README").write_text("seed\n", encoding="utf-8")
        self.git(self.seed, "add", "README")
        self.git(self.seed, "commit", "--quiet", "-m", "seed")
        self.git(self.seed, "remote", "add", "origin", str(self.remote))
        self.git(self.seed, "push", "--quiet", "--set-upstream", "origin", "main")
        self.run_cmd("git", "--git-dir", str(self.remote), "symbolic-ref", "HEAD", "refs/heads/main")
        self.run_cmd("git", "clone", "--quiet", str(self.remote), str(self.clone_a))
        self.run_cmd("git", "clone", "--quiet", str(self.remote), str(self.clone_b))
        for clone in (self.clone_a, self.clone_b):
            self.git(clone, "config", "user.name", "Authority test")
            self.git(clone, "config", "user.email", "test@example.invalid")
        self.store_a = GitPushRefStore(self.clone_a)
        self.store_b = GitPushRefStore(self.clone_b)
        self.clock_a = Clock()
        self.clock_b = Clock()
        self.auth_a = self.authority(self.store_a, self.clock_a)
        self.auth_b = self.authority(self.store_b, self.clock_b)
        self.issue = ResourceIdentity("example/project", ResourceKind.ISSUE, 34)

    def run_cmd(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(args, env=self.env, text=True, capture_output=True, check=True)

    def git(self, repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            env=self.env,
            text=True,
            capture_output=True,
            check=True,
        )

    def authority(self, store: GitPushRefStore, clock: Clock) -> SharedAuthority:
        return SharedAuthority(
            store,
            heartbeat_interval_seconds=5,
            missed_heartbeat_count=2,
            verify_delay_seconds=0,
            monotonic=clock,
            utc_ms_clock=lambda: 1700000000123,
            sleeper=lambda _: None,
            max_observation_gap_seconds=6,
            observer_id="test-environment",
        )

    def test_malformed_persisted_observation_clocks_are_discarded(self) -> None:
        resource = ResourceIdentity("example/project", ResourceKind.ISSUE, 34)
        key = json.dumps(resource.to_dict(), sort_keys=True, separators=(",", ":"))
        entry = {
            "resource": resource.to_dict(),
            "oid": "a" * 40,
            "generation": "old",
            "heartbeat_sequence": 0,
            "observed_since_monotonic": 90.0,
            "last_observed_monotonic": 90.0,
            "ready_at_monotonic": 100.0,
            "observation_token": "token",
            "takeover_operation_id": "operation",
            "takeover_generation": "new",
        }

        malformed = [
            (field, value)
            for field in (
                "observed_since_monotonic",
                "last_observed_monotonic",
                "ready_at_monotonic",
            )
            for value in (float("nan"), float("inf"), float("-inf"), 10**400, -(10**400))
        ]
        malformed.extend(
            (
                ("last_observed_monotonic", 80.0),
                ("ready_at_monotonic", 80.0),
            )
        )

        for field, value in malformed:
            with self.subTest(field=field, value=value):
                stored_entry = {**entry, field: value}

                class ObservationStore:
                    def __init__(self, observation):
                        self.observation = observation

                    def read_observations(self):
                        return {"test-environment": {key: self.observation}}

                authority = SharedAuthority(
                    object(),
                    observation_store=ObservationStore(stored_entry),
                    monotonic=Clock(100),
                    max_observation_gap_seconds=1000,
                    observer_id="test-environment",
                )
                self.assertNotIn(resource, authority._observations)

    def test_persisted_ready_deadline_must_match_configured_stale_interval(self) -> None:
        cases = (
            (ResourceIdentity("example/project", ResourceKind.ISSUE, 34), 90.001),
            (ResourceIdentity("example/project", ResourceKind.ISSUE, 35), 1e308),
        )
        for resource, persisted_ready_at in cases:
            with self.subTest(ready_at=persisted_ready_at):
                owner = self.auth_a.acquire(resource, "host-a", f"run-{resource.number}")
                key = json.dumps(resource.to_dict(), sort_keys=True, separators=(",", ":"))
                self.store_b.write_observations(
                    {
                        "test-environment": {
                            key: {
                                "resource": resource.to_dict(),
                                "oid": owner.oid,
                                "generation": owner.record.generation,
                                "heartbeat_sequence": owner.record.heartbeat_sequence,
                                "observed_since_monotonic": 90.0,
                                "last_observed_monotonic": 90.0,
                                "ready_at_monotonic": persisted_ready_at,
                                "observation_token": f"token-{resource.number}",
                                "takeover_operation_id": f"operation-{resource.number}",
                                "takeover_generation": f"generation-{resource.number}",
                            }
                        }
                    }
                )
                self.clock_b.value = 95.0
                restarted = self.authority(self.store_b, self.clock_b)
                observation = restarted.observe_staleness(resource)

                with self.assertRaises(ClaimConflict):
                    restarted.takeover(resource, observation, "host-b", f"replacement-{resource.number}")
                self.assertEqual(observation.ready_at_monotonic, 105.0)

    def test_overlong_persisted_observation_clock_is_discarded(self) -> None:
        resource = ResourceIdentity("example/project", ResourceKind.ISSUE, 34)
        key = json.dumps(resource.to_dict(), sort_keys=True, separators=(",", ":"))
        entry = {
            "resource": resource.to_dict(),
            "oid": "a" * 40,
            "generation": "old",
            "heartbeat_sequence": 0,
            "observed_since_monotonic": 90.0,
            "last_observed_monotonic": 90.0,
            "ready_at_monotonic": 100.0,
            "observation_token": "token",
            "takeover_operation_id": "operation",
            "takeover_generation": "new",
        }
        serialized = json.dumps({"test-environment": {"observations": {key: entry}}}).replace(
            '"ready_at_monotonic": 100.0', '"ready_at_monotonic": ' + "9" * 5000
        )
        observation_path = self.root / "overlong-observations.json"
        observation_path.write_text(serialized, encoding="utf-8")
        self.store_a.observation_store_path = observation_path

        authority = self.authority(self.store_a, Clock(100))

        self.assertNotIn(resource, authority._observations)

    def test_same_millisecond_has_unique_generation_and_remote_read_fetches_objects(self) -> None:
        winner = self.auth_a.acquire(
            self.issue, "host-a", "run-a", claim_id_utc_ms=1700000000123, operation_id="acquire-a"
        )
        retry = self.auth_a.acquire(
            self.issue, "host-a", "run-a", claim_id_utc_ms=1700000000123, operation_id="acquire-a"
        )
        remote = self.auth_b.read(self.issue)
        self.assertIsNotNone(remote)
        self.assertEqual(remote.record.claim_id_utc_ms, winner.record.claim_id_utc_ms)
        self.assertEqual(remote.record.generation, winner.record.generation)
        self.assertEqual(retry.record.generation, winner.record.generation)
        self.assertNotEqual(winner.record.claim_id_utc_ms, int(winner.record.generation.replace("-", "")[:12], 16))

    def test_read_records_fetches_live_shared_claims_for_the_steward_scan(self) -> None:
        pattern = f"{CLAIM_REF_PREFIX}/*"
        self.assertEqual(self.store_b.read_records(pattern), {})
        acquired = self.auth_a.acquire(
            self.issue, "host-a", "run-a", claim_id_utc_ms=1700000000123, operation_id="steward-read"
        )
        records = self.store_b.read_records(pattern)
        self.assertEqual(records[self.issue.ref], acquired.record)

    def test_claim_ref_prefix_is_not_shadowed_by_a_local_constant(self) -> None:
        source = Path(__file__).read_text(encoding="utf-8")
        self.assertTrue("\nCLAIM_REF_PREFIX =" not in source, "local claim prefix shadows the import")

    def test_read_records_rejects_a_record_stored_under_another_resource_ref(self) -> None:
        acquired = self.auth_a.acquire(
            self.issue, "host-a", "run-a", claim_id_utc_ms=1700000000123, operation_id="steward-mismatch"
        )
        oid = self.store_a.write_record(acquired.record)
        wrong_ref = f"{CLAIM_REF_PREFIX}/issue-35"
        self.assertTrue(self.store_a.compare_and_swap({wrong_ref: (None, oid)}))
        with self.assertRaisesRegex(RefStoreError, "state at .* names another resource"):
            self.store_b.read_records(f"{CLAIM_REF_PREFIX}/*")

    def test_two_independent_clones_racing_for_absent_ref_have_one_winner(self) -> None:
        barrier = Barrier(2)

        def compete(authority: SharedAuthority, host: str) -> bool:
            barrier.wait(timeout=120)
            try:
                authority.acquire(self.issue, host, f"run-{host}", claim_id_utc_ms=1234)
                return True
            except ClaimConflict:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda item: compete(*item), ((self.auth_a, "a"), (self.auth_b, "b"))))
        self.assertEqual(sum(results), 1)
        self.assertIsNotNone(self.auth_a.read(self.issue))

    def test_stale_observation_persists_across_authority_instances_and_fences_old_owner(self) -> None:
        owner = self.auth_a.acquire(self.issue, "host-a", "run-a")
        first = self.auth_b.observe_staleness(self.issue)
        self.assertIsNotNone(first)
        with self.assertRaises(ClaimConflict):
            self.auth_b.takeover(self.issue, first, "host-b", "run-b")

        self.clock_b.value = 5
        continued = self.auth_b.observe_staleness(self.issue)
        self.assertEqual(continued.observation_token, first.observation_token)
        self.clock_b.value = 10
        # A new CLI invocation reconstructs the authority with the same local
        # Git directory, so it resumes the same monotonic observation.
        restarted = self.authority(GitPushRefStore(self.clone_b), self.clock_b)
        resumed = restarted.observe_staleness(self.issue)
        self.assertEqual(resumed.observation_token, first.observation_token)
        replacement = restarted.takeover(self.issue, resumed, "host-b", "run-b")
        self.assertNotEqual(owner.record.generation, replacement.record.generation)
        self.assertFalse(self.auth_a.verify(self.issue, owner.record.generation, owner.record.run_id))
        with self.assertRaises(LostOwnership):
            self.auth_a.heartbeat(self.issue, owner.record.generation, owner.record.run_id)

    def test_observation_gap_and_read_failure_restart_the_monotonic_period(self) -> None:
        self.auth_a.acquire(self.issue, "host-a", "run-a")
        initial = self.auth_b.observe_staleness(self.issue)
        self.clock_b.value = 16
        with self.assertRaises(ClaimConflict):
            self.auth_b.takeover(self.issue, initial, "host-b", "run-b")
        # The persisted observation expired at the bounded gap and is renewed.
        renewed = self.authority(GitPushRefStore(self.clone_b), self.clock_b).observe_staleness(self.issue)
        self.assertNotEqual(renewed.observation_token, initial.observation_token)

        read_ref = self.store_b.read_ref
        self.store_b.read_ref = lambda ref: (_ for _ in ()).throw(RuntimeError("offline"))
        with self.assertRaises(RuntimeError):
            self.auth_b.observe_staleness(self.issue)
        self.store_b.read_ref = read_ref
        self.clock_b.value = 20
        after_failure = self.auth_b.observe_staleness(self.issue)
        self.assertNotEqual(after_failure.observation_token, renewed.observation_token)
        with self.assertRaises(ClaimConflict):
            self.auth_b.takeover(self.issue, after_failure, "host-b", "run-b")

    def test_default_gap_survives_a_github_pause_up_to_one_hourly_reset(self) -> None:
        # Issue 510: GitHub blocks last up to 15 minutes each and stack, and a
        # primary-limit block lasts until the hourly reset, so a one-heartbeat
        # default gap restarted every stale clock before it ripened.
        self.auth_a.acquire(self.issue, "host-a", "run-a")
        clock = Clock()
        observer = SharedAuthority(
            GitPushRefStore(self.clone_b),
            heartbeat_interval_seconds=5,
            missed_heartbeat_count=3,
            verify_delay_seconds=0,
            monotonic=clock,
            utc_ms_clock=lambda: 1700000000123,
            sleeper=lambda _: None,
            observer_id="gap-default",
        )
        initial = observer.observe_staleness(self.issue)
        clock.value = 12  # more than two heartbeats with no look, inside the 15 s stale window
        continued = observer.observe_staleness(self.issue)
        self.assertEqual(continued.observation_token, initial.observation_token)
        self.assertEqual(continued.ready_at_monotonic, 15)
        # A primary-limit block lasts until GitHub's hourly reset, longer than the
        # stale window; the same unchanged claim must keep its clock through it.
        clock.value = 12 + 3500
        ready = observer.observe_staleness(self.issue)
        self.assertEqual(ready.observation_token, initial.observation_token)
        self.assertEqual(observer.takeover(self.issue, ready, "host-b", "run-b").record.run_id, "run-b")

        built = SharedAuthority.from_config(
            {"shared_authority": {"heartbeat_interval_seconds": 5, "missed_heartbeat_count": 3}},
            self.clone_b,
        )
        self.assertEqual(built._max_observation_gap, 15 + 3600)

    def test_observer_lock_accepts_the_existing_maximum_path_name(self) -> None:
        self.auth_a.acquire(self.issue, "host-a", "issue-run")
        directory = self.root / "観測"
        directory.mkdir()
        name_limit = os.pathconf(directory, "PC_NAME_MAX")
        filename = "a" * (name_limit - len(".json.lock")) + ".json"
        self.store_b.observation_store_path = directory / filename
        self.assertEqual(self.store_b.read_observations(), {})
        self.assertEqual(self.auth_b.observe_staleness(self.issue).resource, self.issue)

    def test_overlapping_cli_reads_keep_stale_observations_for_unrelated_claims(self) -> None:
        other_resource = ResourceIdentity("example/project", ResourceKind.PR, 35)
        self.auth_a.acquire(self.issue, "host-a", "run-a")
        self.auth_a.acquire(other_resource, "host-a", "run-a-pr")
        already_started = self.authority(GitPushRefStore(self.clone_b), self.clock_b)

        initial = self.auth_b.observe_staleness(self.issue)
        self.clock_b.value = 5
        self.auth_b.observe_staleness(other_resource)
        continued = already_started.observe_staleness(self.issue)
        self.assertEqual(continued.observation_token, initial.observation_token)
        self.assertEqual(continued.ready_at_monotonic, initial.ready_at_monotonic)

        self.clock_b.value = 10
        later = self.authority(GitPushRefStore(self.clone_b), self.clock_b)
        reloaded = later.observe_staleness(self.issue)
        self.assertEqual(reloaded.observation_token, initial.observation_token)
        self.assertEqual(len(self.store_b.read_observations()["test-environment"]["observations"]), 2)
        replacement = later.takeover(self.issue, reloaded, "host-b", "run-b")
        self.assertEqual(replacement.record.environment_id, "host-b")

    def test_unrelated_updates_during_each_read_keep_the_mature_clock(self) -> None:
        self.auth_a.acquire(self.issue, "host-a", "issue-run")
        others = [ResourceIdentity("example/project", ResourceKind.PR, n) for n in range(35, 38)]
        for resource in others:
            self.auth_a.acquire(resource, "host-a", f"pr-run-{resource.number}")
        observer = self.authority(GitPushRefStore(self.clone_b), self.clock_b)
        self.auth_b.missed_heartbeat_count = 3
        observer.missed_heartbeat_count = 3
        initial = self.auth_b.observe_staleness(self.issue)
        for elapsed in (5, 10):
            self.clock_b.value = elapsed
            self.auth_b.observe_staleness(self.issue)
        original_read = self.auth_b.read
        remaining = iter(others)

        def overlapping_read(resource):
            snapshot = original_read(resource)
            if (other := next(remaining, None)) is not None:
                observer.observe_staleness(other)
            return snapshot

        self.auth_b.read = overlapping_read
        self.clock_b.value = 15
        ready = self.auth_b.observe_staleness(self.issue)
        self.assertIsNotNone(ready)
        self.assertEqual(ready.observation_token, initial.observation_token)
        self.assertEqual(ready.ready_at_monotonic, 15)
        self.assertEqual(ready.last_observed_monotonic, 15)

    def test_unrelated_new_clock_does_not_reject_takeover(self) -> None:
        other = ResourceIdentity("example/project", ResourceKind.PR, 35)
        self.auth_a.acquire(self.issue, "host-a", "issue-run")
        self.auth_a.acquire(other, "host-a", "pr-run")
        observer = self.authority(GitPushRefStore(self.clone_b), self.clock_b)
        for elapsed in (0, 5, 10):
            self.clock_b.value = elapsed
            ready = self.auth_b.observe_staleness(self.issue)
        observer.observe_staleness(other)
        replacement = self.auth_b.takeover(self.issue, ready, "host-b", "replacement")
        self.assertEqual(replacement.record.run_id, "replacement")

    def test_blocked_remote_read_does_not_hold_other_observers(self) -> None:
        other_resource = ResourceIdentity("example/project", ResourceKind.PR, 35)
        self.auth_a.acquire(self.issue, "host-a", "run-a")
        self.auth_a.acquire(other_resource, "host-a", "run-a-pr")
        fast = self.authority(GitPushRefStore(self.clone_b), self.clock_b)
        started, release = Event(), Event()
        original_read = self.auth_b.read

        def blocked_read(resource):
            started.set()
            if not release.wait(600):
                raise AssertionError("test left the remote read blocked")
            return original_read(resource)

        self.auth_b.read = blocked_read
        with ThreadPoolExecutor(max_workers=2) as pool:
            slow_result = pool.submit(self.auth_b.observe_staleness, self.issue)
            try:
                self.assertTrue(started.wait(120))
                fast_result = pool.submit(fast.observe_staleness, other_resource)
                self.assertEqual(fast_result.result(timeout=120).resource, other_resource)
            finally:
                release.set()
            self.assertEqual(slow_result.result(timeout=120).resource, self.issue)

    def test_stalled_observation_leaves_same_authority_heartbeats_live(self) -> None:
        self.auth_a.acquire(self.issue, "host-a", "issue-run")
        other = ResourceIdentity("example/project", ResourceKind.PR, 35)
        owner = self.auth_b.acquire(other, "host-b", "pr-run")
        started, release = Event(), Event()
        original_read = self.auth_b.read

        def blocked_read(resource):
            if resource == self.issue:
                started.set()
                if not release.wait(600):
                    raise AssertionError("test left the remote read blocked")
            return original_read(resource)

        self.auth_b.read = blocked_read
        with ThreadPoolExecutor(max_workers=2) as pool:
            observation = pool.submit(self.auth_b.observe_staleness, self.issue)
            try:
                self.assertTrue(started.wait(120))
                beat = pool.submit(self.auth_b.heartbeat, other, owner.record.generation, "pr-run")
                self.assertEqual(beat.result(timeout=120).record.heartbeat_sequence, 1)
            finally:
                release.set()
            self.assertEqual(observation.result(timeout=120).resource, self.issue)

    def test_concurrent_outage_interruption_fences_preexisting_takeover_observation(self) -> None:
        owner = self.auth_a.acquire(self.issue, "host-a", "run-a")
        other_resource = ResourceIdentity("example/project", ResourceKind.PR, 35)
        self.auth_a.acquire(other_resource, "host-a", "run-a-pr")
        initial = self.auth_b.observe_staleness(self.issue)
        self.clock_b.value = 5
        continued = self.auth_b.observe_staleness(self.issue)
        self.auth_b.observe_staleness(other_resource)
        self.assertEqual(continued.observation_token, initial.observation_token)
        stale_process = self.authority(GitPushRefStore(self.clone_b), self.clock_b)
        stale_process_observation = stale_process.observe_staleness(self.issue)
        self.assertEqual(stale_process_observation.observation_token, continued.observation_token)

        # A restarted selector detects a registry outage before it reads this
        # claim and invalidates the observer's persisted continuity. The old
        # process then tries its already-ready observation without observing or
        # saving again; its cached epoch must not authorize takeover.
        restarted = self.authority(GitPushRefStore(self.clone_b), self.clock_b)
        restarted.interrupt_observations()
        self.clock_b.value = 10
        with self.assertRaisesRegex(ClaimConflict, "continuity was interrupted"):
            self.auth_b.takeover(self.issue, continued, "host-b", "run-b")
        with self.assertRaisesRegex(RefStoreError, "changed in another CLI process"):
            stale_process._persist_observations()

        # A stale process must not adopt the new epoch while retaining cached
        # records for resources other than the one it is currently clearing.
        stale_process.interrupt_observations(other_resource)
        with self.assertRaises(ClaimConflict):
            stale_process.takeover(self.issue, stale_process_observation, "host-b", "run-b")

        current = self.auth_a.read(self.issue)
        self.assertEqual(current.record.generation, owner.record.generation)
        self.assertEqual(self.store_b.read_observations()["test-environment"]["observations"], {})

    def test_heartbeat_resets_staleness_and_lost_generation_cannot_update_checkpoint(self) -> None:
        owner = self.auth_a.acquire(self.issue, "host-a", "run-a")
        first = self.auth_b.observe_staleness(self.issue)
        self.auth_a.heartbeat(self.issue, owner.record.generation, owner.record.run_id, sequence=1)
        self.clock_b.value = 20
        renewed = self.auth_b.observe_staleness(self.issue)
        self.assertNotEqual(first.oid, renewed.oid)
        with self.assertRaises(ClaimConflict):
            self.auth_b.takeover(self.issue, renewed, "host-b", "run-b")

    def test_guarded_multi_ref_update_is_atomic_and_exact_lease_conflicts(self) -> None:
        branch_ref = "refs/heads/fix/issue-34-demo"
        owner = self.auth_a.acquire(
            self.issue, "host-a", "run-a", owned_branch_ref=branch_ref
        )
        first_ref = checkpoint_ref_for(self.issue, owner.record.generation, owner.record.run_id)
        second_ref = branch_ref
        seed_oid = self.store_a.write_json({"seed": True}, "registry.json")
        self.assertTrue(self.store_a.compare_and_swap({first_ref: (None, seed_oid)}))
        self.assertEqual(self.store_b.read_ref(first_ref), seed_oid)
        one = self.store_a.write_json({"next": 1}, "registry.json", parent_oid=seed_oid)
        two = self.store_a.write_json({"next": 2}, "registry.json", parent_oid=seed_oid)
        other = self.store_b.write_json({"racer": True}, "registry.json", parent_oid=seed_oid)
        self.assertTrue(self.store_b.compare_and_swap(
            {second_ref: (None, other)}, allowed_refs=(second_ref,)
        ))

        before_claim = self.auth_a.read(self.issue).oid
        result = self.auth_a.guarded_update_refs(
            self.issue,
            owner.record.generation,
            owner.record.run_id,
            {first_ref: (seed_oid, one), second_ref: (None, two)},
            operation_id="multi-update-fails",
        )
        self.assertFalse(result)
        self.assertEqual(self.store_a.read_ref(first_ref), seed_oid)
        self.assertEqual(self.auth_a.read(self.issue).oid, before_claim)

        with self.assertRaises(ValueError):
            self.auth_a.guarded_update_refs(
                self.issue,
                owner.record.generation,
                owner.record.run_id,
                {"refs/heads/unrelated": (None, one)},
            )
        with self.assertRaises(ValueError):
            self.auth_a.guarded_update_refs(
                self.issue,
                owner.record.generation,
                owner.record.run_id,
                {f"{CLAIM_REF_PREFIX}/issue-999": (None, one)},
            )

    def test_exact_lease_success_reconciles_lost_push_response_and_rejects_noop(self) -> None:
        owner = self.auth_a.acquire(self.issue, "host-a", "run-a")
        branch_ref = "refs/heads/fix/issue-34-demo"
        branch_owner = self.auth_b.acquire(
            self.issue, "host-b", "run-b", owned_branch_ref=branch_ref,
            expected_oid=self.auth_a.release(self.issue, owner.record.generation, owner.record.run_id).oid,
            allow_released=True,
        )
        commit = self.store_b.write_json({"head": "new"}, "branch.json", parent_oid=self.git(self.clone_b, "rev-parse", "main").stdout.strip())
        original_git = self.store_b._git

        def drop_push_reply(*args: str, **kwargs):
            result = original_git(*args, **kwargs)
            if args and args[0] == "push" and result.returncode == 0:
                return subprocess.CompletedProcess(result.args, 1, "", "connection closed after receive")
            return result

        self.store_b._git = drop_push_reply
        updated = self.auth_b.guarded_update_refs(
            self.issue,
            branch_owner.record.generation,
            branch_owner.record.run_id,
            {branch_ref: (None, commit)},
            operation_id="branch-update",
        )
        self.store_b._git = original_git
        self.assertEqual(self.store_b.read_ref(branch_ref), commit)
        self.assertEqual(updated.record.operation_id, "branch-update")
        with self.assertRaises(ValueError):
            self.store_b.compare_and_swap({branch_ref: (commit, commit)}, allowed_refs=(branch_ref,))

    def test_exact_owned_branch_deletion_is_atomic_with_claim_advance(self) -> None:
        branch_ref = "refs/heads/fix/issue-34-delete-me"
        owner = self.auth_a.acquire(
            self.issue, "host-a", "run-a", owned_branch_ref=branch_ref
        )
        branch_oid = self.store_a.write_json({"branch": "old"}, "branch.json")
        self.assertTrue(self.store_a.compare_and_swap(
            {branch_ref: (None, branch_oid)}, allowed_refs=(branch_ref,)
        ))
        result = self.auth_a.guarded_update_refs(
            self.issue,
            owner.record.generation,
            owner.record.run_id,
            {branch_ref: (branch_oid, None)},
            operation_id="delete-owned-branch",
        )
        self.assertNotIsInstance(result, bool)
        self.assertIsNone(self.store_a.read_ref(branch_ref))
        self.assertEqual(result.record.operation_id, "delete-owned-branch")

        with self.assertRaises(ValueError):
            self.store_a.compare_and_swap(
                {f"{CLAIM_REF_PREFIX}/issue-34": (result.oid, None)},
                allowed_refs=(f"{CLAIM_REF_PREFIX}/issue-34",),
            )

    def test_screenshot_evidence_ref_is_pr_and_generation_scoped(self) -> None:
        pr = ResourceIdentity("example/project", ResourceKind.PR, 91)
        owner = self.auth_a.acquire(pr, "host-a", "run-pr")
        evidence_ref = screenshot_ref_for(pr, owner.record.generation)
        commit = self.store_a.write_json({"sealed": True}, "evidence.json")
        self.auth_a.guarded_update_refs(
            pr,
            owner.record.generation,
            owner.record.run_id,
            {evidence_ref: (None, commit)},
            operation_id="evidence-op",
        )
        self.assertEqual(self.store_a.read_ref(evidence_ref), commit)
        with self.assertRaises(ValueError):
            self.auth_a.guarded_update_refs(
                pr,
                owner.record.generation,
                owner.record.run_id,
                {screenshot_ref_for(pr, "other-generation"): (None, commit)},
            )
        with self.assertRaises(ValueError):
            screenshot_ref_for(self.issue, owner.record.generation)

    def test_checkpoint_publication_persists_confirmation_after_heartbeat_and_takeover(self) -> None:
        owner = self.auth_a.acquire(self.issue, "host-a", "run-a")
        checkpoint_ref = checkpoint_ref_for(self.issue, owner.record.generation, owner.record.run_id)
        checkpoint_oid = self.store_a.write_json({"checkpoint": 1}, "manifest.json")
        publication = self.auth_a.guarded_update_refs(
            self.issue,
            owner.record.generation,
            owner.record.run_id,
            {checkpoint_ref: (None, checkpoint_oid)},
            operation_id="checkpoint-op",
            checkpoint_ref=checkpoint_ref,
            checkpoint_oid=checkpoint_oid,
        )
        self.assertEqual(publication.record.checkpoint_operation_id, "checkpoint-op")
        heartbeat = self.auth_a.heartbeat(self.issue, owner.record.generation, owner.record.run_id)
        self.assertEqual(heartbeat.record.checkpoint_ref, checkpoint_ref)
        self.assertEqual(heartbeat.record.checkpoint_oid, checkpoint_oid)
        self.assertEqual(heartbeat.record.checkpoint_operation_id, "checkpoint-op")
        first = self.auth_b.observe_staleness(self.issue)
        self.clock_b.value = 5
        self.auth_b.observe_staleness(self.issue)
        self.clock_b.value = 10
        recovered = self.auth_b.takeover(self.issue, first, "host-b", "run-b")
        self.assertEqual(recovered.record.checkpoint_ref, checkpoint_ref)
        self.assertEqual(recovered.record.checkpoint_oid, checkpoint_oid)
        self.assertEqual(recovered.record.checkpoint_operation_id, "checkpoint-op")

        with self.assertRaises(ValueError):
            self.auth_a.guarded_update_refs(
                self.issue,
                recovered.record.generation,
                recovered.record.run_id,
                {f"refs/heads/pr-chain-staging/issue-34/{recovered.record.generation}/another-run": (None, checkpoint_oid)},
            )

    def test_parked_reacquire_preserves_remote_checkpoint_and_branch_for_resume(self) -> None:
        pr = ResourceIdentity("example/project", ResourceKind.PR, 92)
        branch = "refs/heads/featureA"
        owner = self.auth_a.acquire(pr, "host-a", "run-a", owned_branch_ref=branch)
        checkpoint_ref = checkpoint_ref_for(pr, owner.record.generation, owner.record.run_id)
        checkpoint_oid = self.store_a.write_json({"snapshot": "durable"}, "manifest.json")
        self.auth_a.guarded_update_refs(
            pr, owner.record.generation, owner.record.run_id,
            {checkpoint_ref: (None, checkpoint_oid)}, operation_id="parked-checkpoint",
            checkpoint_ref=checkpoint_ref, checkpoint_oid=checkpoint_oid,
        )
        parked = self.auth_a.park(
            pr, owner.record.generation, owner.record.run_id, reason="waiting for CI",
            wake_condition="checks completed", stage="ci",
            wake_updated_at_utc_ms=1700000000000,
        )
        self.assertEqual(parked.record.wake_updated_at_utc_ms, 1700000000000)
        self.assertEqual(self.auth_b.read(pr).record.wake_updated_at_utc_ms, 1700000000000)
        resumed = self.auth_b.acquire(
            pr, "host-b", "run-b", expected_oid=parked.oid, wake_condition_satisfied=True,
        )
        self.assertNotEqual(resumed.record.generation, owner.record.generation)
        self.assertEqual(resumed.record.stage, "ci")
        self.assertEqual(resumed.record.owned_branch_ref, branch)
        self.assertEqual(resumed.record.checkpoint_ref, checkpoint_ref)
        self.assertEqual(resumed.record.checkpoint_oid, checkpoint_oid)
        self.assertEqual(resumed.record.checkpoint_operation_id, "parked-checkpoint")
        self.assertIsNone(resumed.record.wake_condition)
        self.assertIsNone(resumed.record.wake_updated_at_utc_ms)
        self.assertIsNone(resumed.record.park_reason)
        self.assertEqual(self.store_b.read_ref(checkpoint_ref), checkpoint_oid)

    def test_release_reacquire_keeps_completed_issue_pr_association(self) -> None:
        issue = ResourceIdentity("example/project", ResourceKind.ISSUE, 93)
        pr = ResourceIdentity("example/project", ResourceKind.PR, 94)
        owner = self.auth_a.acquire(issue, "host-a", "run-a")
        handoff = self.auth_a.begin_handoff(
            issue, owner.record.generation, owner.record.run_id, pr,
            branch="featureA", operation_id="issue-93-pr-94",
        )
        self.auth_a.verify_after_delay(pr, handoff.pull_request.record.generation,
                                       owner.record.run_id, delay_seconds=0)
        released = self.auth_a.complete_handoff(
            issue, owner.record.generation, owner.record.run_id, pr,
            handoff.pull_request.record.generation, operation_id=handoff.operation_id,
        ).issue
        resumed = self.auth_b.acquire(
            issue, "host-b", "run-b", expected_oid=released.oid, allow_released=True,
        )
        self.assertEqual(resumed.record.handoff_operation_id, handoff.operation_id)
        self.assertEqual(resumed.record.handoff_resource, pr)
        self.assertEqual(resumed.record.handoff_branch, "featureA")
        self.assertEqual(resumed.record.handoff_status, "complete")
        self.assertEqual(resumed.record.linked_resources, (pr,))

    def test_owned_branch_validation_allows_topic_ref_and_reserves_operations(self) -> None:
        pr = ResourceIdentity("example/project", ResourceKind.PR, 95)
        authority = SharedAuthority(self.store_a, default_branch="trunk")
        owner = authority.acquire(pr, "host-a", "run-topic", owned_branch_ref="refs/heads/featureA")
        self.assertEqual(owner.record.owned_branch_ref, "refs/heads/featureA")
        for forbidden in ("refs/heads/trunk", "refs/heads/main", "refs/heads/evidence",
                          "refs/heads/discovery", "refs/heads/state", "refs/heads/capacity",
                          "refs/heads/pr-chain-evidence/pr-95/anything"):
            with self.subTest(forbidden=forbidden), self.assertRaises(ValueError):
                authority.acquire(pr, "host-b", "run-" + str(len(forbidden)), owned_branch_ref=forbidden)

    def test_repository_scope_effects_release_reacquire_and_wrong_resource_fence(self) -> None:
        repository = ResourceIdentity("example/project", ResourceKind.REPOSITORY)
        issue = ResourceIdentity("example/project", ResourceKind.ISSUE, 77)
        owner = self.auth_a.acquire(repository, "host-a", "run-a", operation_id="repo-acquire")
        self.assertEqual(owner.ref, f"{CLAIM_REF_PREFIX}/repository")
        self.assertFalse(self.auth_a.verify(issue, owner.record.generation, owner.record.run_id))
        with self.assertRaises(LostOwnership):
            self.auth_a.heartbeat(issue, owner.record.generation, owner.record.run_id)

        observation = self.auth_b.observe_staleness(repository)
        self.clock_b.value = 5
        self.auth_b.observe_staleness(repository)
        self.clock_b.value = 10
        owner = self.auth_b.takeover(repository, observation, "host-b", "run-b")
        self.assertTrue(self.auth_b.verify(repository, owner.record.generation, owner.record.run_id))

        started = self.auth_a.begin_effect(owner, "create-issue-77", "create_issue", {"title": "test"})
        self.assertTrue(started.started)
        self.assertFalse(self.auth_a.begin_effect(owner, "create-issue-77", "create_issue", {"title": "test"}).started)
        with self.assertRaises(PendingEffect):
            self.auth_a.release(repository, owner.record.generation, owner.record.run_id)
        self.auth_a.heartbeat(repository, owner.record.generation, owner.record.run_id)
        completed = self.auth_a.finish_effect(owner, "create-issue-77", {"number": 77})
        self.assertEqual(completed.result, {"number": 77})
        self.assertEqual(
            self.auth_a.begin_effect(owner, "create-issue-77", "create_issue", {"title": "test"}).result,
            {"number": 77},
        )
        released = self.auth_a.release(repository, owner.record.generation, owner.record.run_id)
        replacement = self.auth_b.acquire(
            repository, "host-b", "run-b", expected_oid=released.oid, allow_released=True
        )
        self.assertNotEqual(replacement.record.generation, owner.record.generation)

    def test_issue_to_pr_handoff_is_idempotent_and_releases_issue_only_after_verification(self) -> None:
        owner = self.auth_a.acquire(self.issue, "host-a", "run-a")
        pr = ResourceIdentity("example/project", ResourceKind.PR, 88)
        handoff = self.auth_a.begin_handoff(
            self.issue,
            owner.record.generation,
            owner.record.run_id,
            pr,
            branch="fix/issue-34-demo",
            operation_id="handoff-34-88",
        )
        again = self.auth_a.begin_handoff(
            self.issue,
            owner.record.generation,
            owner.record.run_id,
            pr,
            branch="fix/issue-34-demo",
            operation_id="handoff-34-88",
        )
        self.assertEqual(again.pull_request.record.generation, handoff.pull_request.record.generation)
        self.assertEqual(self.auth_a.read(self.issue).record.lifecycle, ClaimLifecycle.CLAIMED)
        self.assertTrue(self.auth_a.verify_after_delay(
            pr, handoff.pull_request.record.generation, owner.record.run_id, delay_seconds=0
        ))
        completed = self.auth_a.complete_handoff(
            self.issue,
            owner.record.generation,
            owner.record.run_id,
            pr,
            handoff.pull_request.record.generation,
            operation_id=handoff.operation_id,
        )
        self.assertEqual(completed.issue.record.lifecycle, ClaimLifecycle.RELEASED)
        self.assertEqual(completed.pull_request.record.lifecycle, ClaimLifecycle.WORKING)
        retry = self.auth_a.complete_handoff(
            self.issue,
            owner.record.generation,
            owner.record.run_id,
            pr,
            handoff.pull_request.record.generation,
            operation_id=handoff.operation_id,
        )
        self.assertEqual(retry.issue.oid, completed.issue.oid)

    def test_handoff_retries_same_generation_heartbeat_from_another_authority(self) -> None:
        owner = self.auth_a.acquire(self.issue, "host-a", "run-a")
        pr = ResourceIdentity("example/project", ResourceKind.PR, 89)
        heartbeat_authority = self.authority(self.store_a, self.clock_b)
        compare = self.store_a.compare_and_swap
        raced = False

        def heartbeat_then_compare(updates, *, allowed_refs=()):
            nonlocal raced
            if not raced and self.issue.ref in updates and pr.ref in updates:
                raced = True
                heartbeat_authority.heartbeat(
                    self.issue, owner.record.generation, owner.record.run_id, stage="build"
                )
            return compare(updates, allowed_refs=allowed_refs)

        self.store_a.compare_and_swap = heartbeat_then_compare
        handoff = self.auth_a.begin_handoff(
            self.issue,
            owner.record.generation,
            owner.record.run_id,
            pr,
            branch="fix/issue-34-heartbeat-race",
            operation_id="handoff-34-89-heartbeat-race",
        )
        self.store_a.compare_and_swap = compare

        self.assertTrue(raced)
        self.assertEqual(handoff.issue.record.heartbeat_sequence, 1)
        self.assertEqual(handoff.issue.record.stage, "build")
        self.assertEqual(handoff.issue.record.handoff_status, "pending")
        self.assertEqual(handoff.pull_request.record.handoff_status, "pending")

    def test_release_retries_same_generation_heartbeat_during_commit(self) -> None:
        owner = self.auth_a.acquire(self.issue, "host-a", "run-a")
        heartbeat_authority = self.authority(self.store_b, self.clock_b)
        compare = self.store_a.compare_and_swap
        raced = False

        def heartbeat_then_compare(updates, *, allowed_refs=()):
            nonlocal raced
            update = updates.get(self.issue.ref)
            if not raced and update is not None:
                record = self.store_a.read_record(update[1])
                if record.lifecycle is ClaimLifecycle.RELEASED:
                    raced = True
                    heartbeat_authority.heartbeat(
                        self.issue, owner.record.generation, owner.record.run_id, stage="finalizing"
                    )
            return compare(updates, allowed_refs=allowed_refs)

        self.store_a.compare_and_swap = heartbeat_then_compare
        try:
            released = self.auth_a.release(self.issue, owner.record.generation, owner.record.run_id)
        finally:
            self.store_a.compare_and_swap = compare

        self.assertTrue(raced)
        self.assertEqual(released.record.lifecycle, ClaimLifecycle.RELEASED)
        self.assertEqual(released.record.heartbeat_sequence, 1)

    def test_park_retries_same_generation_heartbeat_during_commit(self) -> None:
        owner = self.auth_a.acquire(self.issue, "host-a", "run-a")
        heartbeat_authority = self.authority(self.store_b, self.clock_b)
        compare = self.store_a.compare_and_swap
        raced = False

        def heartbeat_then_compare(updates, *, allowed_refs=()):
            nonlocal raced
            update = updates.get(self.issue.ref)
            if not raced and update is not None:
                record = self.store_a.read_record(update[1])
                if record.lifecycle is ClaimLifecycle.WAITING:
                    raced = True
                    heartbeat_authority.heartbeat(
                        self.issue, owner.record.generation, owner.record.run_id, stage="finalizing"
                    )
            return compare(updates, allowed_refs=allowed_refs)

        self.store_a.compare_and_swap = heartbeat_then_compare
        try:
            parked = self.auth_a.park(
                self.issue,
                owner.record.generation,
                owner.record.run_id,
                reason="human review required",
                wake_condition="status:NEEDS-PERSON",
            )
        finally:
            self.store_a.compare_and_swap = compare

        self.assertTrue(raced)
        self.assertEqual(parked.record.lifecycle, ClaimLifecycle.WAITING)
        self.assertEqual(parked.record.heartbeat_sequence, 1)
        self.assertEqual(parked.record.park_reason, "human review required")
        self.assertEqual(parked.record.wake_condition, "status:NEEDS-PERSON")

    def test_release_rejects_generation_change_during_commit(self) -> None:
        owner = self.auth_a.acquire(self.issue, "host-a", "run-a")
        self.auth_b.observe_staleness(self.issue)
        self.clock_b.value = 6
        observation = self.auth_b.observe_staleness(self.issue)
        self.clock_b.value = 10
        observation = self.auth_b.observe_staleness(self.issue)
        self.assertIsNotNone(observation)
        compare = self.store_a.compare_and_swap
        taken_over = False

        def takeover_then_compare(updates, *, allowed_refs=()):
            nonlocal taken_over
            update = updates.get(self.issue.ref)
            if not taken_over and update is not None:
                record = self.store_a.read_record(update[1])
                if record.lifecycle is ClaimLifecycle.RELEASED:
                    taken_over = True
                    self.auth_b.takeover(self.issue, observation, "host-b", "run-b")
            return compare(updates, allowed_refs=allowed_refs)

        self.store_a.compare_and_swap = takeover_then_compare
        try:
            with self.assertRaises(ClaimConflict) as raised:
                self.auth_a.release(self.issue, owner.record.generation, owner.record.run_id)
        finally:
            self.store_a.compare_and_swap = compare

        self.assertTrue(taken_over)
        self.assertIs(type(raised.exception), ClaimConflict)
        current = self.auth_a.read(self.issue)
        self.assertEqual(current.record.run_id, "run-b")
        self.assertEqual(current.record.lifecycle, ClaimLifecycle.CLAIMED)

    def test_park_rejects_generation_change_during_commit(self) -> None:
        owner = self.auth_a.acquire(self.issue, "host-a", "run-a")
        self.auth_b.observe_staleness(self.issue)
        self.clock_b.value = 6
        observation = self.auth_b.observe_staleness(self.issue)
        self.clock_b.value = 10
        observation = self.auth_b.observe_staleness(self.issue)
        self.assertIsNotNone(observation)
        compare = self.store_a.compare_and_swap
        taken_over = False

        def takeover_then_compare(updates, *, allowed_refs=()):
            nonlocal taken_over
            update = updates.get(self.issue.ref)
            if not taken_over and update is not None:
                record = self.store_a.read_record(update[1])
                if record.lifecycle is ClaimLifecycle.WAITING:
                    taken_over = True
                    self.auth_b.takeover(self.issue, observation, "host-b", "run-b")
            return compare(updates, allowed_refs=allowed_refs)

        self.store_a.compare_and_swap = takeover_then_compare
        try:
            with self.assertRaises(ClaimConflict) as raised:
                self.auth_a.park(
                    self.issue,
                    owner.record.generation,
                    owner.record.run_id,
                    reason="human review required",
                    wake_condition="status:NEEDS-PERSON",
                )
        finally:
            self.store_a.compare_and_swap = compare

        self.assertTrue(taken_over)
        self.assertIs(type(raised.exception), ClaimConflict)
        current = self.auth_a.read(self.issue)
        self.assertEqual(current.record.run_id, "run-b")
        self.assertEqual(current.record.lifecycle, ClaimLifecycle.CLAIMED)

    def test_handoff_does_not_retry_checkpoint_change_as_heartbeat(self) -> None:
        owner = self.auth_a.acquire(self.issue, "host-a", "run-a")
        pr = ResourceIdentity("example/project", ResourceKind.PR, 90)
        checkpoint_ref = checkpoint_ref_for(self.issue, owner.record.generation, owner.record.run_id)
        checkpoint_oid = self.store_a.write_json({"checkpoint": "race"}, "manifest.json")
        checkpoint_authority = self.authority(self.store_a, self.clock_b)
        compare = self.store_a.compare_and_swap
        raced = False

        def checkpoint_then_compare(updates, *, allowed_refs=()):
            nonlocal raced
            if not raced and self.issue.ref in updates and pr.ref in updates:
                raced = True
                checkpoint_authority.guarded_update_refs(
                    self.issue,
                    owner.record.generation,
                    owner.record.run_id,
                    {checkpoint_ref: (None, checkpoint_oid)},
                    operation_id="checkpoint-before-handoff",
                    checkpoint_ref=checkpoint_ref,
                    checkpoint_oid=checkpoint_oid,
                )
            return compare(updates, allowed_refs=allowed_refs)

        self.store_a.compare_and_swap = checkpoint_then_compare
        with self.assertRaises(ClaimConflict):
            self.auth_a.begin_handoff(
                self.issue,
                owner.record.generation,
                owner.record.run_id,
                pr,
                branch="fix/issue-34-checkpoint-race",
                operation_id="handoff-34-90-checkpoint-race",
            )
        self.store_a.compare_and_swap = compare

        self.assertTrue(raced)
        current = self.auth_a.read(self.issue)
        self.assertEqual(current.record.checkpoint_ref, checkpoint_ref)
        self.assertEqual(current.record.checkpoint_oid, checkpoint_oid)
        self.assertIsNone(self.auth_a.read(pr))

    def test_complete_handoff_retries_issue_and_pr_heartbeats(self) -> None:
        owner = self.auth_a.acquire(self.issue, "host-a", "run-a")
        pr = ResourceIdentity("example/project", ResourceKind.PR, 91)
        handoff = self.auth_a.begin_handoff(
            self.issue,
            owner.record.generation,
            owner.record.run_id,
            pr,
            branch="fix/issue-34-complete-heartbeat-race",
            operation_id="handoff-34-91-complete-heartbeat-race",
        )
        heartbeat_authority = self.authority(self.store_a, self.clock_b)
        compare = self.store_a.compare_and_swap
        raced = False

        def heartbeat_then_compare(updates, *, allowed_refs=()):
            nonlocal raced
            if not raced and self.issue.ref in updates and pr.ref in updates:
                raced = True
                heartbeat_authority.heartbeat(
                    self.issue, owner.record.generation, owner.record.run_id, stage="verify"
                )
                heartbeat_authority.heartbeat(
                    pr,
                    handoff.pull_request.record.generation,
                    owner.record.run_id,
                    stage="build",
                )
            return compare(updates, allowed_refs=allowed_refs)

        self.store_a.compare_and_swap = heartbeat_then_compare
        completed = self.auth_a.complete_handoff(
            self.issue,
            owner.record.generation,
            owner.record.run_id,
            pr,
            handoff.pull_request.record.generation,
            operation_id=handoff.operation_id,
        )
        self.store_a.compare_and_swap = compare

        self.assertTrue(raced)
        self.assertEqual(completed.issue.record.lifecycle, ClaimLifecycle.RELEASED)
        self.assertEqual(completed.issue.record.heartbeat_sequence, 1)
        self.assertEqual(completed.issue.record.stage, "verify")
        self.assertEqual(completed.pull_request.record.lifecycle, ClaimLifecycle.WORKING)
        self.assertEqual(completed.pull_request.record.heartbeat_sequence, 1)
        self.assertEqual(completed.pull_request.record.stage, "build")

    def test_active_pr_join_releases_only_secondary_issue_and_preserves_pr_owner(self) -> None:
        issue = ResourceIdentity("example/project", ResourceKind.ISSUE, 201)
        pr = ResourceIdentity("example/project", ResourceKind.PR, 202)
        issue_owner = self.auth_a.acquire(issue, "host-a", "issue-run")
        pr_owner = self.auth_b.acquire(pr, "host-b", "pr-run")
        pr_working = self.auth_b.heartbeat(
            pr, pr_owner.record.generation, pr_owner.record.run_id, stage="review"
        )

        # Return a false transport result after the atomic write to model a
        # caller observing an ambiguous acknowledgement.
        compare = self.store_a.compare_and_swap

        def lose_reply(updates, *, allowed_refs=()):
            self.assertTrue(compare(updates, allowed_refs=allowed_refs))
            return False

        self.store_a.compare_and_swap = lose_reply
        joined = self.auth_a.link_issue_to_active_pr(
            issue,
            issue_owner.record.generation,
            issue_owner.record.run_id,
            pr,
            pr_generation=pr_working.record.generation,
            pr_run_id=pr_working.record.run_id,
            pr_expected_oid=pr_working.oid,
            operation_id="issue-201-joins-pr-202",
        )
        self.store_a.compare_and_swap = compare

        self.assertEqual(joined.issue.record.lifecycle, ClaimLifecycle.RELEASED)
        self.assertEqual(joined.issue.record.generation, issue_owner.record.generation)
        self.assertEqual(joined.issue.record.run_id, issue_owner.record.run_id)
        self.assertEqual(joined.issue.record.handoff_status, "complete")
        self.assertEqual(joined.issue.record.handoff_resource, pr)
        self.assertEqual(joined.pull_request.record.generation, pr_working.record.generation)
        self.assertEqual(joined.pull_request.record.run_id, pr_working.record.run_id)
        self.assertEqual(joined.pull_request.record.lifecycle, ClaimLifecycle.WORKING)
        self.assertEqual(joined.pull_request.record.stage, "review")
        self.assertIn(issue, joined.pull_request.record.linked_resources)
        self.assertFalse(self.auth_a.verify(issue, issue_owner.record.generation, issue_owner.record.run_id))

        retry = self.auth_b.link_issue_to_active_pr(
            issue,
            issue_owner.record.generation,
            issue_owner.record.run_id,
            pr,
            pr_generation=pr_working.record.generation,
            pr_run_id=pr_working.record.run_id,
            pr_expected_oid=pr_working.oid,
            operation_id="issue-201-joins-pr-202",
        )
        self.assertEqual(retry.issue.oid, joined.issue.oid)
        self.assertEqual(retry.pull_request.record.generation, pr_working.record.generation)

    def test_active_pr_join_retries_heartbeat_and_rejects_generation_change(self) -> None:
        issue = ResourceIdentity("example/project", ResourceKind.ISSUE, 203)
        pr = ResourceIdentity("example/project", ResourceKind.PR, 204)
        issue_owner = self.auth_a.acquire(issue, "host-a", "issue-run")
        pr_owner = self.auth_b.acquire(pr, "host-b", "pr-run")
        compare = self.store_a.compare_and_swap
        raced = False

        def heartbeat_then_compare(updates, *, allowed_refs=()):
            nonlocal raced
            if not raced:
                raced = True
                self.auth_b.heartbeat(pr, pr_owner.record.generation, pr_owner.record.run_id, stage="fix")
            return compare(updates, allowed_refs=allowed_refs)

        self.store_a.compare_and_swap = heartbeat_then_compare
        joined = self.auth_a.link_issue_to_active_pr(
            issue,
            issue_owner.record.generation,
            issue_owner.record.run_id,
            pr,
            pr_generation=pr_owner.record.generation,
            pr_run_id=pr_owner.record.run_id,
            pr_expected_oid=pr_owner.oid,
            operation_id="issue-203-joins-pr-204",
        )
        self.store_a.compare_and_swap = compare
        self.assertTrue(raced)
        self.assertEqual(joined.pull_request.record.stage, "fix")
        self.assertEqual(joined.pull_request.record.generation, pr_owner.record.generation)

        released = self.auth_b.release(pr, pr_owner.record.generation, pr_owner.record.run_id)
        replacement = self.auth_b.acquire(
            pr, "host-b", "pr-run-next", expected_oid=released.oid, allow_released=True
        )
        other_issue = ResourceIdentity("example/project", ResourceKind.ISSUE, 205)
        other_owner = self.auth_a.acquire(other_issue, "host-a", "other-issue-run")
        with self.assertRaises(LostOwnership):
            self.auth_a.link_issue_to_active_pr(
                other_issue,
                other_owner.record.generation,
                other_owner.record.run_id,
                pr,
                pr_generation=pr_owner.record.generation,
                pr_run_id=pr_owner.record.run_id,
                pr_expected_oid=replacement.oid,
                operation_id="wrong-generation-join",
            )

    def test_active_pr_join_rejects_pending_effects_and_conflicting_links(self) -> None:
        issue = ResourceIdentity("example/project", ResourceKind.ISSUE, 206)
        pr = ResourceIdentity("example/project", ResourceKind.PR, 207)
        issue_owner = self.auth_a.acquire(issue, "host-a", "issue-run")
        pr_owner = self.auth_b.acquire(pr, "host-b", "pr-run")
        self.auth_a.begin_effect(issue_owner, "pending-create", "create_comment", {"body": "wait"})
        with self.assertRaises(PendingEffect):
            self.auth_a.link_issue_to_active_pr(
                issue,
                issue_owner.record.generation,
                issue_owner.record.run_id,
                pr,
                pr_generation=pr_owner.record.generation,
                pr_run_id=pr_owner.record.run_id,
                pr_expected_oid=pr_owner.oid,
                operation_id="pending-effect-join",
            )

        self.auth_a.finish_effect(issue_owner, "pending-create", {"comment": 1})
        other_pr = ResourceIdentity("example/project", ResourceKind.PR, 208)
        self.auth_a.begin_handoff(
            issue,
            issue_owner.record.generation,
            issue_owner.record.run_id,
            other_pr,
            branch="featureA",
            operation_id="different-pr-handoff",
        )
        with self.assertRaises(ClaimConflict):
            self.auth_a.link_issue_to_active_pr(
                issue,
                issue_owner.record.generation,
                issue_owner.record.run_id,
                pr,
                pr_generation=pr_owner.record.generation,
                pr_run_id=pr_owner.record.run_id,
                pr_expected_oid=pr_owner.oid,
                operation_id="conflicting-pr-join",
            )

    def test_handoff_links_only_unowned_or_released_secondary_issue_refs(self) -> None:
        primary = ResourceIdentity("example/project", ResourceKind.ISSUE, 211)
        related_released = ResourceIdentity("example/project", ResourceKind.ISSUE, 212)
        related_live = ResourceIdentity("example/project", ResourceKind.ISSUE, 213)
        related_waiting = ResourceIdentity("example/project", ResourceKind.ISSUE, 214)
        related_absent = ResourceIdentity("example/project", ResourceKind.ISSUE, 215)
        pr = ResourceIdentity("example/project", ResourceKind.PR, 216)
        primary_owner = self.auth_a.acquire(primary, "host-a", "primary-run")
        released_owner = self.auth_a.acquire(related_released, "host-a", "released-run")
        self.auth_a.release(
            related_released, released_owner.record.generation, released_owner.record.run_id
        )
        live_owner = self.auth_a.acquire(related_live, "host-b", "live-run")
        waiting_owner = self.auth_a.acquire(related_waiting, "host-b", "waiting-run")
        waiting = self.auth_a.park(
            related_waiting,
            waiting_owner.record.generation,
            waiting_owner.record.run_id,
            reason="waiting",
            wake_condition="resume",
        )

        result = self.auth_a.begin_handoff(
            primary,
            primary_owner.record.generation,
            primary_owner.record.run_id,
            pr,
            branch="featureA",
            operation_id="primary-211-pr-216",
            linked_issues=(related_released, related_live, related_waiting, related_absent),
        )
        self.assertEqual(result.skipped_resources, (related_live, related_waiting))
        self.assertIn(primary, result.pull_request.record.linked_resources)
        self.assertIn(related_released, result.pull_request.record.linked_resources)
        self.assertIn(related_absent, result.pull_request.record.linked_resources)
        self.assertNotIn(related_live, result.pull_request.record.linked_resources)
        self.assertNotIn(related_waiting, result.pull_request.record.linked_resources)
        self.assertEqual(self.auth_b.read(related_live).oid, live_owner.oid)
        self.assertEqual(self.auth_b.read(related_waiting).oid, waiting.oid)
        self.assertEqual(self.auth_b.read(related_released).record.lifecycle, ClaimLifecycle.RELEASED)
        self.assertIn(pr, self.auth_b.read(related_released).record.linked_resources)
        self.assertEqual(self.auth_b.read(related_absent).record.lifecycle, ClaimLifecycle.RELEASED)
        self.assertIn(pr, self.auth_b.read(related_absent).record.linked_resources)

        retry = self.auth_b.begin_handoff(
            primary,
            primary_owner.record.generation,
            primary_owner.record.run_id,
            pr,
            branch="featureA",
            operation_id="primary-211-pr-216",
            linked_issues=(related_released, related_live, related_waiting, related_absent),
        )
        self.assertEqual(retry.skipped_resources, (related_live, related_waiting))
        self.assertEqual(retry.pull_request.record.generation, result.pull_request.record.generation)

    def test_factory_reads_proposed_split_workflow_settings(self) -> None:
        config = {
            "workflow": {
                "parallel_services": {"heartbeat": {"interval_seconds": 77, "missed_before_stale": 4}},
                "ownership_verification": {"wait_seconds": 3},
            },
            "shared_authority": {"observer_id": "env-a"},
        }
        authority = SharedAuthority.from_config(config, self.clone_a)
        self.assertEqual(authority.heartbeat_interval_seconds, 77)
        self.assertEqual(authority.missed_heartbeat_count, 4)
        self.assertEqual(authority.verify_delay_seconds, 3)
        self.assertEqual(authority._observer_id, "env-a")

    def test_registry_json_commit_is_readable_from_an_independent_clone(self) -> None:
        ref = f"{CLAIM_REF_PREFIX}/environments"
        oid = self.store_a.write_json({"schema_version": 1, "items": {"a": 1}}, "environments.json")
        self.assertTrue(self.store_a.compare_and_swap({ref: (None, oid)}))
        remote_oid = self.store_b.read_ref(ref)
        self.assertEqual(remote_oid, oid)
        self.assertEqual(self.store_b.read_json(oid, "environments.json"), {"schema_version": 1, "items": {"a": 1}})


if __name__ == "__main__":
    unittest.main()
