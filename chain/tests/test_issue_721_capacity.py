"""#721: stale and finished shared claims do not permanently consume build capacity."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_capacity
import shared_steps
from shared_authority import (
    ClaimLifecycle,
    GitPushRefStore,
    LostOwnership,
    ResourceIdentity,
    ResourceKind,
    SharedAuthority,
)

REPOSITORY = "sample/example"


class Clock:
    def __init__(self, value: int = 1_700_000_000_000):
        self.value = value

    def __call__(self) -> int:
        return self.value


class Issue721CapacityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        subprocess.run(["git", "init", "--bare", "-q", str(root / "origin")], check=True)
        checkout = root / "worker"
        subprocess.run(["git", "clone", "-q", str(root / "origin"), str(checkout)], check=True)
        self.clock = Clock()
        self.authority = SharedAuthority(
            GitPushRefStore(checkout),
            heartbeat_interval_seconds=10,
            missed_heartbeat_count=3,
            verify_delay_seconds=0,
            utc_ms_clock=self.clock,
        )
        self.open_prs: set[int] = set()

    def claim(self, number: int):
        self.open_prs.add(number)
        return self.authority.acquire(
            ResourceIdentity(REPOSITORY, ResourceKind.PR, number),
            "worker-a",
            f"run-{number}",
        )

    def reserve(self, snapshot, limit: int, *, track_open: bool = False):
        options = {}
        if track_open:
            options["open_pr_numbers"] = lambda: set(self.open_prs)
        return shared_capacity.reserve(
            self.authority,
            snapshot,
            max_focus=limit,
            max_open_prs=-1,
            open_pr_count=lambda: set(self.open_prs),
            **options,
        )

    def test_old_heartbeats_free_capacity_without_deleting_claims(self):
        holders = [self.claim(number) for number in range(1, 13)]
        for holder in holders:
            self.assertTrue(self.reserve(holder, 12))

        self.clock.value += 30_001
        pickup = self.claim(99)
        self.assertTrue(self.reserve(pickup, 12))
        for holder in holders:
            current = self.authority.read(holder.record.resource)
            self.assertEqual(current.record.generation, holder.record.generation)

    def test_recent_heartbeats_still_fill_capacity(self):
        holders = [self.claim(number) for number in range(1, 13)]
        for holder in holders:
            self.assertTrue(self.reserve(holder, 12))

        pickup = self.claim(99)
        self.assertFalse(self.reserve(pickup, 12))

    def test_released_owner_loses_capacity_without_name_error(self):
        snapshot = self.claim(1)
        self.authority.release(
            snapshot.record.resource,
            snapshot.record.generation,
            snapshot.record.run_id,
            stage="released-before-reserve",
        )

        with self.assertRaises(LostOwnership):
            self.reserve(snapshot, 1)

    def test_returning_claim_is_kept_and_recounted_after_its_slot_is_reused(self):
        holder = self.claim(1)
        self.assertTrue(self.reserve(holder, 1))
        self.clock.value += 30_001
        replacement = self.claim(2)
        self.assertTrue(self.reserve(replacement, 1))

        resumed = self.authority.heartbeat(
            holder.record.resource, holder.record.generation, holder.record.run_id
        )
        self.assertTrue(self.reserve(resumed, 1))
        pickup = self.claim(3)
        self.assertFalse(self.reserve(pickup, 1))
        current = self.authority.read(holder.record.resource)
        self.assertEqual(current.record.generation, holder.record.generation)

    def test_multiple_returning_claims_overbook_by_at_most_one(self):
        holders = [self.claim(number) for number in (1, 2)]
        for holder in holders:
            self.assertTrue(self.reserve(holder, 2))
        self.clock.value += 30_001
        replacements = [self.claim(number) for number in (3, 4)]
        for replacement in replacements:
            self.assertTrue(self.reserve(replacement, 2))

        resumed = [
            self.authority.heartbeat(holder.record.resource, holder.record.generation, holder.record.run_id)
            for holder in holders
        ]
        results = []
        for snapshot in resumed:
            accepted = self.reserve(snapshot, 2)
            results.append(accepted)
            if not accepted:
                self.authority.release(
                    snapshot.record.resource,
                    snapshot.record.generation,
                    snapshot.record.run_id,
                    stage="capacity-full",
                )
        self.assertEqual(sorted(results), [False, True])

        claims = holders + replacements
        current = [self.authority.read(claim.record.resource).record for claim in claims]
        active = sum(record.lifecycle.value in {"claimed", "working", "transferring"} for record in current)
        self.assertLessEqual(active, 3)
        for claim, record in zip(claims, current):
            self.assertEqual(record.generation, claim.record.generation)

    def test_concurrent_returners_keep_one_claim(self):
        holders = [self.claim(number) for number in (1, 2)]
        for holder in holders:
            self.assertTrue(self.reserve(holder, 2))
        self.clock.value += 30_001
        replacements = [self.claim(number) for number in (3, 4)]
        for replacement in replacements:
            self.assertTrue(self.reserve(replacement, 2))

        resumed = [
            self.authority.heartbeat(holder.record.resource, holder.record.generation, holder.record.run_id)
            for holder in holders
        ]
        barrier = Barrier(2)
        rows = [{"number": number, "author": {"login": "owner"}} for number in (1, 2, 3, 4)]

        def verify(snapshot):
            ctx = SimpleNamespace(
                pc=SimpleNamespace(
                    DRY=False,
                    LIM={"prs_at_once": 2, "max_open_prs": -1},
                    is_our_author=lambda _login: True,
                ),
                limits={},
                shared=SimpleNamespace(
                    pr_snapshot=snapshot,
                    pr_number=snapshot.record.resource.number,
                    issue_snapshot=None,
                    issue_number=None,
                    verification_delay=0,
                    handoff=False,
                ),
                why="",
            )
            barrier.wait()
            return shared_steps._verify(ctx, "pr", delay=False)

        with (
            patch("shared_steps._authority", return_value=self.authority),
            patch("shared_steps._open_prs", return_value=rows),
            patch("shared_steps._activate"),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            results = list(pool.map(verify, resumed))
        states = [self.authority.read(holder.record.resource).record.lifecycle.value for holder in holders]
        self.assertEqual(results.count(True), 1, (results, states))
        self.assertEqual(states.count("released"), 1, states)

    def test_capacity_pass_skips_a_concurrent_closed_release_conflict(self):
        closed = self.claim(41)
        self.assertTrue(self.reserve(closed, 2, track_open=True))
        self.open_prs.remove(41)
        pickup = self.claim(42)
        store = self.authority.store
        real_cas = store.compare_and_swap
        raced = False

        def competing_close(changes):
            nonlocal raced
            if not raced and closed.record.resource.ref in changes:
                current = self.authority.read(closed.record.resource)
                rival = replace(
                    current.record,
                    lifecycle=ClaimLifecycle.RELEASED,
                    stage="closed",
                    wake_condition=None,
                    wake_updated_at_utc_ms=None,
                    park_reason=None,
                    operation_id="rival-release",
                )
                rival_oid = store.write_record(rival, current.oid)
                self.assertTrue(real_cas({current.ref: (current.oid, rival_oid)}))
                raced = True
            return real_cas(changes)

        store.compare_and_swap = competing_close
        ctx = SimpleNamespace(
            pc=SimpleNamespace(
                DRY=False,
                LIM={"prs_at_once": 2, "max_open_prs": -1},
                is_our_author=lambda _login: True,
            ),
            limits={},
            shared=SimpleNamespace(
                pr_snapshot=pickup,
                pr_number=42,
                issue_snapshot=None,
                issue_number=None,
                verification_delay=0,
                handoff=False,
                config={},
                owner=None,
                publisher_factory=lambda *_args: object(),
                verified=False,
            ),
            why="",
            pr=None,
        )
        with (
            patch("shared_steps._authority", return_value=self.authority),
            patch(
                "shared_steps._open_prs",
                return_value=[{"number": 42, "author": {"login": "owner"}}],
            ),
            patch("shared_steps._activate"),
            patch("shared_steps._start_supervisor"),
        ):
            result = shared_steps._verify(ctx, "pr", delay=False)
        self.assertTrue(raced)
        self.assertIs(result, True, ctx.why)

    def test_closed_pull_request_claim_ends_on_the_next_capacity_pass(self):
        closed = self.claim(1)
        self.assertTrue(self.reserve(closed, 1, track_open=True))
        self.open_prs.remove(1)
        next_pickup = self.claim(2)

        self.assertTrue(self.reserve(next_pickup, 1, track_open=True))
        current = self.authority.read(closed.record.resource)
        self.assertEqual(current.record.lifecycle.value, "released")
        reopened = self.authority.acquire(
            current.record.resource,
            "worker-b",
            "run-reopened",
            expected_oid=current.oid,
            allow_released=True,
        )
        self.assertNotEqual(reopened.record.generation, current.record.generation)

    def test_closed_claim_ends_on_a_lap_without_a_new_pickup(self):
        closed = self.claim(1)
        self.assertTrue(self.reserve(closed, 1, track_open=True))
        self.open_prs.remove(1)

        shared_capacity.reconcile_closed_claims(
            self.authority, open_pr_numbers=lambda: set(self.open_prs)
        )

        current = self.authority.read(closed.record.resource)
        self.assertEqual(current.record.lifecycle.value, "released")

    def test_empty_lap_keeps_claim_when_pull_request_reopens_before_release(self):
        closed = self.claim(1)
        self.assertTrue(self.reserve(closed, 2, track_open=True))
        self.open_prs.remove(1)
        release = self.authority.release_closed_pull_request
        release_attempted = []

        def reopen_before_release(snapshot):
            self.open_prs.add(1)
            release_attempted.append(True)
            return release(snapshot)

        self.authority.release_closed_pull_request = reopen_before_release
        shared_capacity.reconcile_closed_claims(
            self.authority, open_pr_numbers=set(self.open_prs)
        )

        current = self.authority.read(closed.record.resource)
        self.assertEqual(release_attempted, [True])
        self.assertEqual(current.record.lifecycle.value, "claimed")

    def test_empty_lap_keeps_claim_when_pr_reopens_before_release_cas(self):
        closed = self.claim(1)
        self.assertTrue(self.reserve(closed, 2, track_open=True))
        self.open_prs.remove(1)
        store = self.authority.store
        real_cas = store.compare_and_swap
        reopened = False

        def reopen_before_cas(changes):
            nonlocal reopened
            if not reopened and closed.record.resource.ref in changes:
                self.open_prs.add(1)
                reopened = True
            return real_cas(changes)

        store.compare_and_swap = reopen_before_cas
        shared_capacity.reconcile_closed_claims(
            self.authority, open_pr_numbers=lambda: set(self.open_prs)
        )

        current = self.authority.read(closed.record.resource)
        self.assertTrue(reopened)
        self.assertEqual(current.record.lifecycle.value, "claimed")

    def test_capacity_pass_keeps_claim_when_pr_reopens_before_release_cas(self):
        closed = self.claim(1)
        self.assertTrue(self.reserve(closed, 2, track_open=True))
        self.open_prs.remove(1)
        pickup = self.claim(2)
        store = self.authority.store
        real_cas = store.compare_and_swap
        reopened = False

        def reopen_before_cas(changes):
            nonlocal reopened
            if not reopened and closed.record.resource.ref in changes:
                self.open_prs.add(1)
                reopened = True
            return real_cas(changes)

        store.compare_and_swap = reopen_before_cas
        self.assertTrue(self.reserve(pickup, 2, track_open=True))

        current = self.authority.read(closed.record.resource)
        self.assertTrue(reopened)
        self.assertEqual(current.record.lifecycle.value, "claimed")
        registry_ref = self.authority.store.read_ref(shared_capacity.REF)
        registry = self.authority.store.read_json(registry_ref, shared_capacity.FILE)
        reservation = next(
            entry for entry in registry["slots"] if entry["resource"]["number"] == 1
        )
        self.assertEqual(reservation["generation"], closed.record.generation)

    def test_capacity_pass_keeps_claim_when_pull_request_reopens_before_release(self):
        closed = self.claim(1)
        self.assertTrue(self.reserve(closed, 2, track_open=True))
        self.open_prs.remove(1)
        pickup = self.claim(2)
        release = self.authority.release_closed_pull_request

        def reopen_before_release(snapshot):
            self.open_prs.add(1)
            return release(snapshot)

        self.authority.release_closed_pull_request = reopen_before_release
        self.assertTrue(self.reserve(pickup, 2, track_open=True))

        current = self.authority.read(closed.record.resource)
        self.assertEqual(current.record.lifecycle.value, "claimed")

    def test_empty_lap_keeps_reopened_generation_after_close_snapshot(self):
        closed = self.claim(1)
        self.assertTrue(self.reserve(closed, 2, track_open=True))
        self.open_prs.remove(1)
        release = self.authority.release_closed_pull_request
        reopened = []

        def release_after_reopen(snapshot):
            ended = self.authority.release(
                closed.record.resource, closed.record.generation, closed.record.run_id
            )
            reopened.append(
                self.authority.acquire(
                    closed.record.resource,
                    "worker-b",
                    "run-reopened",
                    expected_oid=ended.oid,
                    allow_released=True,
                )
            )
            return release(snapshot)

        self.authority.release_closed_pull_request = release_after_reopen
        shared_capacity.reconcile_closed_claims(
            self.authority, open_pr_numbers=lambda: set(self.open_prs)
        )

        current = self.authority.read(closed.record.resource)
        self.assertEqual(current.record.generation, reopened[0].record.generation)
        self.assertEqual(current.record.lifecycle.value, "claimed")

    def test_capacity_pass_keeps_reopened_generation_after_close_snapshot(self):
        closed = self.claim(1)
        self.assertTrue(self.reserve(closed, 2, track_open=True))
        self.open_prs.remove(1)
        next_pickup = self.claim(2)
        release = self.authority.release_closed_pull_request
        reopened = []

        def release_after_reopen(snapshot):
            ended = self.authority.release(
                closed.record.resource, closed.record.generation, closed.record.run_id
            )
            reopened.append(
                self.authority.acquire(
                    closed.record.resource,
                    "worker-b",
                    "run-reopened",
                    expected_oid=ended.oid,
                    allow_released=True,
                )
            )
            return release(snapshot)

        self.authority.release_closed_pull_request = release_after_reopen
        self.assertTrue(self.reserve(next_pickup, 2, track_open=True))

        current = self.authority.read(closed.record.resource)
        self.assertEqual(current.record.generation, reopened[0].record.generation)
        self.assertEqual(current.record.lifecycle.value, "claimed")

    def test_capacity_reservation_keeps_effect_started_during_closed_cleanup(self):
        closed = self.claim(41)
        self.assertTrue(self.reserve(closed, 2, track_open=True))
        self.open_prs.remove(41)
        pickup = self.claim(42)
        release = self.authority.release_closed_pull_request

        def start_effect_before_release(snapshot):
            self.authority.begin_effect(
                snapshot, "write-41", "stage-comment", {"message": "started"}
            )
            return release(snapshot)

        self.authority.release_closed_pull_request = start_effect_before_release
        ctx = SimpleNamespace(
            pc=SimpleNamespace(
                DRY=False,
                LIM={"prs_at_once": 2, "max_open_prs": -1},
                is_our_author=lambda _login: True,
            ),
            limits={},
            shared=SimpleNamespace(
                pr_snapshot=pickup,
                pr_number=42,
                issue_snapshot=None,
                issue_number=None,
                verification_delay=0,
                handoff=False,
                config={},
                owner=None,
                publisher_factory=lambda *_args: object(),
                verified=False,
            ),
            why="",
            pr=None,
        )
        with (
            patch("shared_steps._authority", return_value=self.authority),
            patch(
                "shared_steps._open_prs",
                return_value=[{"number": 42, "author": {"login": "owner"}}],
            ),
            patch("shared_steps._start_supervisor"),
        ):
            self.assertTrue(shared_steps._verify(ctx, "pr", delay=False))

        current = self.authority.read(closed.record.resource)
        self.assertEqual(current.record.pending_effect["operation_id"], "write-41")
        self.assertTrue(ctx.shared.verified)

    def test_failed_pending_reconciliation_does_not_release_a_reopened_generation(self):
        closed = self.claim(1)
        self.assertTrue(self.reserve(closed, 2, track_open=True))
        self.authority.begin_effect(closed, "effect-1", "stage-comment", {"message": "started"})
        self.open_prs.remove(1)
        reopened = []

        def reconcile_then_reopen(snapshot):
            self.authority.finish_effect(snapshot, "effect-1", {"confirmed": True})
            released = self.authority.release(
                closed.record.resource, snapshot.record.generation, snapshot.record.run_id
            )
            reopened.append(
                self.authority.acquire(
                    closed.record.resource,
                    "worker-b",
                    "run-reopened",
                    expected_oid=released.oid,
                    allow_released=True,
                )
            )
            return False

        next_pickup = self.claim(2)
        self.assertTrue(
            shared_capacity.reserve(
                self.authority,
                next_pickup,
                max_focus=2,
                max_open_prs=-1,
                open_pr_count=lambda: set(self.open_prs),
                open_pr_numbers=lambda: set(self.open_prs),
                reconcile_pending=reconcile_then_reopen,
            )
        )
        final = self.authority.read(closed.record.resource)
        self.assertEqual(final.record.generation, reopened[0].record.generation)
        self.assertEqual(final.record.lifecycle.value, "claimed")
        registry_ref = self.authority.store.read_ref(shared_capacity.REF)
        registry = self.authority.store.read_json(registry_ref, shared_capacity.FILE)
        reservation = next(
            (
                entry
                for entry in registry["slots"]
                if entry["resource"]["number"] == closed.record.resource.number
            ),
            None,
        )
        self.assertIsNotNone(reservation)
        self.assertEqual(reservation["generation"], reopened[0].record.generation)

    def test_automatic_selection_does_not_initialize_authority_without_shared_config(self):
        ctx = SimpleNamespace(
            pc=SimpleNamespace(DRY=False, STOPFILE=self.authority.store.repo_path / "STOP"),
            external_entry="auto",
            external_context={},
            shared=SimpleNamespace(config={}, workflow={}, authority=None),
            why="",
        )
        with (
            patch("shared_steps._register_environment"),
            patch("shared_steps._choose", return_value=None),
            patch(
                "shared_steps._authority",
                side_effect=RuntimeError("authority is not configured"),
            ) as authority,
        ):
            self.assertEqual(shared_steps.shared_select(ctx, {}), "none")
            authority.assert_not_called()

    def test_doctor_does_not_report_capacity_unavailable_without_shared_mode(self):
        root = Path(__file__).resolve().parents[2]
        script = """import importlib.machinery
import importlib.util
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

root = Path.cwd()
sys.path.insert(0, str(root / "chain" / "tests"))
import fixture_config

with tempfile.TemporaryDirectory() as temporary:
    scratch = Path(temporary)
    os.environ.update(
        PR_CHAIN_CONFIG=fixture_config.path(),
        KIT_WORK=str(scratch / "work"),
        PR_CHAIN_WT_ROOT=str(scratch / "wt"),
    )
    sys.path.insert(0, str(root / "chain"))
    loader = importlib.machinery.SourceFileLoader("doctor_capacity_test", str(root / "bin" / "pr-chain"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("doctor_capacity_test", loader))
    loader.exec_module(module)
    module.config.SHARED_CONFIG = None
    module.WORK.mkdir(parents=True, exist_ok=True)
    module.system_temp_warning = lambda: None
    module.github_lines = lambda: []
    module.gh_client = lambda: SimpleNamespace(prs=lambda **_kwargs: [])
    module.pr_state_files = lambda: []
    module.pr_leftovers = lambda _number: False
    module.run_janitor = lambda: None
    module.build_history = lambda: []
    module.loop_alive = lambda: True
    rows = module.doctor()
    assert not any(row.get("kind") == "capacity-unavailable" for row in rows), rows
"""
        result = subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_empty_automatic_lap_releases_a_closed_claim(self):
        closed = self.claim(31)
        self.assertTrue(self.reserve(closed, 2))
        self.open_prs.remove(31)
        ctx = SimpleNamespace(
            pc=SimpleNamespace(DRY=False, STOPFILE=self.authority.store.repo_path / "STOP"),
            external_entry="auto",
            external_context={},
            shared=SimpleNamespace(
                config={"github": {}}, open_pr_numbers=lambda: set(self.open_prs), owner=None
            ),
            why="",
        )
        with (
            patch("shared_steps._register_environment"),
            patch("shared_steps._choose", return_value=None),
            patch("shared_steps._authority", return_value=self.authority),
            patch("shared_steps._read_only_observer", return_value=True),
        ):
            self.assertEqual(shared_steps.shared_select(ctx, {}), "none")
        current = self.authority.read(closed.record.resource)
        self.assertEqual(current.record.lifecycle.value, "released")

    def test_closed_cleanup_keeps_automatic_selection_alive_if_effect_starts(self):
        closed = self.claim(32)
        self.assertTrue(self.reserve(closed, 2))
        self.open_prs.remove(32)
        release = self.authority.release_closed_pull_request

        def start_effect_before_release(snapshot):
            self.authority.begin_effect(
                snapshot, "write-32", "stage-comment", {"message": "started"}
            )
            return release(snapshot)

        self.authority.release_closed_pull_request = start_effect_before_release
        ctx = SimpleNamespace(
            pc=SimpleNamespace(DRY=False, STOPFILE=self.authority.store.repo_path / "STOP"),
            external_entry="auto",
            external_context={},
            shared=SimpleNamespace(
                config={"github": {}}, open_pr_numbers=lambda: set(self.open_prs), owner=None
            ),
            why="",
        )
        with (
            patch("shared_steps._register_environment"),
            patch("shared_steps._choose", return_value=None),
            patch("shared_steps._authority", return_value=self.authority),
            patch("shared_steps._read_only_observer", return_value=True),
        ):
            self.assertEqual(shared_steps.shared_select(ctx, {}), "none")
        current = self.authority.read(closed.record.resource)
        self.assertEqual(current.record.pending_effect["kind"], "stage-comment")

    def test_doctor_reports_when_every_focus_slot_has_a_stale_pending_effect(self):
        holder = self.claim(33)
        self.assertTrue(self.reserve(holder, 1))
        self.authority.begin_effect(
            holder, "write-33", "stage-comment", {"message": "started"}
        )
        self.clock.value += 30_001
        fixture_loader = importlib.machinery.SourceFileLoader(
            "issue721_fixture_config", str(Path(__file__).with_name("fixture_config.py"))
        )
        fixture_spec = importlib.util.spec_from_loader(fixture_loader.name, fixture_loader)
        fixture_config = importlib.util.module_from_spec(fixture_spec)
        fixture_loader.exec_module(fixture_config)

        with tempfile.TemporaryDirectory() as temporary:
            scratch = Path(temporary)
            with patch.dict(
                os.environ,
                {
                    "PR_CHAIN_CONFIG": fixture_config.path(),
                    "KIT_WORK": str(scratch / "work"),
                    "PR_CHAIN_WT_ROOT": str(scratch / "wt"),
                },
            ):
                doctor_loader = importlib.machinery.SourceFileLoader(
                    "issue721_doctor_test", str(Path(__file__).resolve().parents[2] / "bin" / "pr-chain")
                )
                doctor_spec = importlib.util.spec_from_loader(doctor_loader.name, doctor_loader)
                module = importlib.util.module_from_spec(doctor_spec)
                doctor_loader.exec_module(module)

            work = scratch / "work"
            work.mkdir(parents=True, exist_ok=True)
            module.WORK = work
            module.DOCTOR = work / "doctor.json"
            module.LIM = {"prs_at_once": 1}
            module.system_temp_warning = lambda: None
            module.github_lines = list
            module.gh_client = lambda: SimpleNamespace(prs=lambda **_kwargs: [])
            module.pr_state_files = list
            module.pr_leftovers = lambda _number: False
            module.run_janitor = lambda: None
            module.build_history = list
            module.loop_alive = lambda: True
            with (
                patch.object(module.config, "SHARED_CONFIG", {"github": {}}),
                patch.object(SharedAuthority, "from_config", return_value=self.authority),
            ):
                rows = module.doctor()

        held = next(row for row in rows if row.get("kind") == "capacity-held")
        self.assertIn("All 1 focus slots", held["what"])
        self.assertIn("stage-comment", held["what"])

    def test_doctor_uses_configured_capacity_when_return_allowance_overflows(self):
        holders = [self.claim(number) for number in range(1, 14)]
        for holder in holders:
            self.assertTrue(self.reserve(holder, 13))
        for holder in holders[:12]:
            self.authority.begin_effect(
                holder,
                f"write-{holder.record.resource.number}",
                "stage-comment",
                {"message": "started"},
            )

        self.clock.value += 30_001
        self.assertTrue(self.reserve(holders[12], 12))
        self.authority.begin_effect(
            holders[12], "write-13", "stage-comment", {"message": "started"}
        )

        problem = shared_capacity.stale_worker_hold_problem(self.authority, max_focus=12)
        self.assertIsNotNone(problem)
        self.assertTrue(problem["what"].startswith("All 12 focus slots"), problem["what"])

    def test_stale_pending_effect_stays_held_with_a_doctor_reason(self):
        holder = self.claim(1)
        self.assertTrue(self.reserve(holder, 1))
        self.authority.begin_effect(
            holder, "write-1", "stage-comment", {"message": "started"}
        )
        self.clock.value += 30_001
        pickup = self.claim(2)

        self.assertFalse(self.reserve(pickup, 1))
        problem = shared_capacity.stale_worker_hold_problem(self.authority, max_focus=1)
        self.assertIsNotNone(problem)
        self.assertIn("pending effect", problem["what"])
        self.assertIn("stage-comment", problem["what"])
        self.assertEqual(
            self.authority.read(holder.record.resource).record.pending_effect["kind"], "stage-comment"
        )


if __name__ == "__main__":
    unittest.main()
