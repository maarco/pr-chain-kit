"""#658: NEEDS-PERSON parks keep their shared generation and are visible on fresh hosts."""
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
import shared_authority  # noqa: E402
import shared_steps  # noqa: E402

os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("needs_person_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
LABEL_EVENTS = pc.label_events

LABEL = "chain/needs-person"
NUMBER = 7


class FakeAuthority:
    def __init__(self, lifecycle=shared_authority.ClaimLifecycle.WORKING):
        self.snapshot = SimpleNamespace(
            record=SimpleNamespace(
                resource=shared_authority.ResourceIdentity("sample/example", shared_authority.ResourceKind.PR, NUMBER),
                generation="generation-1",
                run_id="run-1",
                lifecycle=lifecycle,
                wake_condition=None,
                park_reason=None,
                wake_updated_at_utc_ms=None,
            ),
            oid="claim-1",
        )
        self.parked = []

    def read(self, _resource):
        return self.snapshot

    def park(self, resource, generation, run_id, *, reason, wake_condition, stage=None,
             wake_updated_at_utc_ms=None, **_kwargs):
        self.parked.append((resource, generation, run_id, reason, wake_condition, stage))
        self.snapshot.record.lifecycle = shared_authority.ClaimLifecycle.WAITING
        self.snapshot.record.park_reason = reason
        self.snapshot.record.wake_condition = wake_condition
        self.snapshot.record.wake_updated_at_utc_ms = wake_updated_at_utc_ms
        return self.snapshot

    def acquire(self, _resource, _environment_id, run_id, **_kwargs):
        self.snapshot.record.generation = "generation-2"
        self.snapshot.record.run_id = run_id
        self.snapshot.record.lifecycle = shared_authority.ClaimLifecycle.CLAIMED
        self.snapshot.record.wake_condition = None
        return self.snapshot


def shared_context(pc_module, authority, row, events):
    pc_module.is_our_author = lambda _author: True
    pc_module.exclusion = lambda *_args: None
    pc_module.batch_pr_reason = lambda *_args: None
    pc_module.pr_info = lambda _number, fresh=False: dict(row)
    pc_module.label_events = lambda _number: list(events)
    return SimpleNamespace(
        pc=pc_module,
        external_entry="auto",
        external_context={},
        shared=SimpleNamespace(enabled=True, authority=authority),
    )


class NeedsPersonParkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="issue-658-")
        self.addCleanup(self.tmp.cleanup)
        pc.WORK = Path(self.tmp.name) / "work"
        pc.LEDGER = pc.WORK / "ledger.jsonl"
        pc.DRY = False
        pc.log = lambda *_args, **_kwargs: None
        pc.chain_label = lambda *_args, **_kwargs: None
        pc.cleanup_pr = lambda *_args, **_kwargs: None
        pc.now = lambda: "2026-12-31T00:00:00"
        pc.set_shared_owner(None)

    def test_die_parks_the_claim_and_records_its_generation(self):
        authority = FakeAuthority()
        owner = SimpleNamespace(
            authority=authority,
            resource=authority.snapshot.record.resource,
            kind="pr",
            number=NUMBER,
            generation="generation-1",
            run_id="run-1",
            supervisor=None,
        )
        row = {
            "number": NUMBER,
            "state": "OPEN",
            "author": {"login": "worker"},
            "baseRefName": pc.CFG.branch,
            "isCrossRepository": False,
            "headRefName": "feature",
            "headRefOid": "head-1",
            "labels": [{"name": LABEL}],
        }
        events = [("labeled", 1)]
        ctx = shared_context(pc, authority, row, events)
        pc.set_shared_owner(owner)
        try:
            pc.die(NUMBER, "NEEDS-PERSON", "approval withdrawn")
        finally:
            pc.set_shared_owner(None)

        end = json.loads(pc.LEDGER.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(end.get("generation"), "generation-1")
        self.assertEqual(authority.snapshot.record.lifecycle, shared_authority.ClaimLifecycle.WAITING)
        self.assertEqual(authority.snapshot.record.wake_condition, "status:NEEDS-PERSON")
        self.assertEqual(authority.parked[0][1:5], (
            "generation-1", "run-1", "approval withdrawn", "status:NEEDS-PERSON",
        ))

        self.assertFalse(shared_steps._pr_is_candidate(ctx, row), "the applied person label keeps the PR parked")
        parked_at = authority.snapshot.record.wake_updated_at_utc_ms / 1000
        row["labels"] = []
        events.append(("unlabeled", parked_at + 1))
        self.assertTrue(shared_steps._pr_is_candidate(ctx, row), "a newer label removal releases the park")

    def test_fresh_host_respects_shared_person_park_without_local_state(self):
        with tempfile.TemporaryDirectory(prefix="issue-658-fresh-") as raw:
            state_path = Path(raw) / "prs" / str(NUMBER) / "STATE.json"
            authority = FakeAuthority(shared_authority.ClaimLifecycle.WAITING)
            authority.snapshot.record.wake_condition = "status:NEEDS-PERSON"
            authority.snapshot.record.park_reason = "approval withdrawn"
            authority.snapshot.record.wake_updated_at_utc_ms = 1_900_000_000_000
            row = {
                "number": NUMBER,
                "state": "OPEN",
                "author": {"login": "worker"},
                "baseRefName": "main",
                "isCrossRepository": False,
                "headRefName": "feature",
                "headRefOid": "head-1",
                "labels": [{"name": LABEL}],
            }
            pc_module = SimpleNamespace(
                REPO="sample/example",
                CFG=SimpleNamespace(branch="main"),
                DRY=False,
                NEEDS_PERSON_LABEL=LABEL,
                is_our_author=lambda _author: True,
                exclusion=lambda *_args: None,
                batch_pr_reason=lambda *_args: None,
                state_path=lambda _number: state_path,
                pr_info=lambda _number, fresh=False: dict(row),
                label_events=lambda _number: [("labeled", 1_899_999_999)],
                log=lambda *_args: None,
            )
            ctx = SimpleNamespace(
                pc=pc_module,
                external_entry="auto",
                external_context={},
                shared=SimpleNamespace(enabled=True, authority=authority),
            )

            self.assertFalse(
                shared_steps._pr_is_candidate(ctx, row),
                "a fresh host must not select a PR held by the shared NEEDS-PERSON claim",
            )

    def test_fresh_host_keeps_legacy_person_park_until_a_newer_label_removal(self):
        with tempfile.TemporaryDirectory(prefix="issue-658-legacy-") as raw:
            state_path = Path(raw) / "prs" / str(NUMBER) / "STATE.json"
            authority = FakeAuthority(shared_authority.ClaimLifecycle.WAITING)
            authority.snapshot.record.wake_condition = "status:NEEDS-PERSON"
            authority.snapshot.record.park_reason = "approval withdrawn"
            authority.snapshot.record.wake_updated_at_utc_ms = None
            authority.store = SimpleNamespace(commit_time_utc_ms=lambda _oid: 1_900_000_000_000)
            row = {
                "number": NUMBER,
                "state": "OPEN",
                "author": {"login": "worker"},
                "baseRefName": "main",
                "isCrossRepository": False,
                "headRefName": "feature",
                "headRefOid": "head-1",
                "labels": [],
            }
            pc_module = SimpleNamespace(
                REPO="sample/example",
                CFG=SimpleNamespace(branch="main"),
                DRY=False,
                NEEDS_PERSON_LABEL=LABEL,
                is_our_author=lambda _author: True,
                exclusion=lambda *_args: None,
                batch_pr_reason=lambda *_args: None,
                state_path=lambda _number: state_path,
                pr_info=lambda _number, fresh=False: dict(row),
                label_events=lambda _number: [("unlabeled", 1_899_999_999)],
                log=lambda *_args: None,
            )
            ctx = SimpleNamespace(
                pc=pc_module,
                external_entry="auto",
                external_context={},
                shared=SimpleNamespace(enabled=True, authority=authority),
            )

            self.assertFalse(shared_steps._pr_is_candidate(ctx, row), "an old removal must not release the park")
            pc_module.label_events = lambda _number: [("unlabeled", 1_900_000_001)]
            self.assertTrue(
                shared_steps._pr_is_candidate(ctx, row),
                "a removal one second after the claim commit releases the park",
            )
            pc_module.label_events = lambda _number: [("unlabeled", 1_900_000_002)]
            self.assertTrue(shared_steps._pr_is_candidate(ctx, row), "a newer removal releases the park")

    def test_no_owner_reparks_waiting_claim_after_an_old_label_removal(self):
        authority = FakeAuthority(shared_authority.ClaimLifecycle.WAITING)
        authority.snapshot.record.wake_condition = "status:NEEDS-PERSON"
        authority.snapshot.record.park_reason = "approval withdrawn"
        authority.snapshot.record.wake_updated_at_utc_ms = 1_900_000_000_000
        row = {
            "number": NUMBER,
            "state": "OPEN",
            "author": {"login": "worker"},
            "baseRefName": pc.CFG.branch,
            "isCrossRepository": False,
            "headRefName": "feature",
            "headRefOid": "head-1",
            "labels": [],
        }
        events = [("unlabeled", 1_900_000_001)]
        ctx = shared_context(pc, authority, row, events)
        pc.SHARED_BATCH_CONTEXT = None

        with (
            mock.patch.object(pc.config, "SHARED_CONFIG", {"workflow": {}}),
            mock.patch.object(pc, "_shared_batch_authority", return_value=authority),
            mock.patch.object(pc.time, "time", return_value=1_900_000_010.5),
            mock.patch.object(pc, "chain_label", side_effect=RuntimeError("label service unavailable")),
        ):
            pc.die(NUMBER, "NEEDS-PERSON", "approval still withdrawn")

        end = json.loads(pc.LEDGER.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(end.get("generation"), "generation-2")
        self.assertEqual(authority.snapshot.record.wake_updated_at_utc_ms, 1_900_000_010_500)
        self.assertFalse(
            shared_steps._pr_is_candidate(ctx, row),
            "a removal before the new park must not release it when the label write fails",
        )

    def test_person_park_keeps_earlier_removal_in_same_timeline_second(self):
        authority = FakeAuthority(shared_authority.ClaimLifecycle.WAITING)
        authority.snapshot.record.wake_condition = "status:NEEDS-PERSON"
        authority.snapshot.record.park_reason = "approval withdrawn"
        authority.snapshot.record.wake_updated_at_utc_ms = 1_900_000_000_500
        row = {
            "number": NUMBER,
            "state": "OPEN",
            "author": {"login": "worker"},
            "baseRefName": pc.CFG.branch,
            "isCrossRepository": False,
            "headRefName": "feature",
            "headRefOid": "head-1",
            "labels": [],
        }
        ctx = shared_context(pc, authority, row, [("unlabeled", 1_900_000_000)])

        self.assertFalse(
            shared_steps._pr_is_candidate(ctx, row),
            "a same-second removal before a millisecond park must not release it",
        )
        pc.label_events = lambda _number: [("unlabeled", 1_900_000_001)]
        self.assertTrue(
            shared_steps._pr_is_candidate(ctx, row),
            "a removal in the next timeline second releases the park",
        )

    def test_person_park_release_preserves_subsecond_timeline_order(self):
        authority = FakeAuthority(shared_authority.ClaimLifecycle.WAITING)
        authority.snapshot.record.wake_condition = "status:NEEDS-PERSON"
        authority.snapshot.record.park_reason = "approval withdrawn"
        authority.snapshot.record.wake_updated_at_utc_ms = 1_900_000_000_500
        row = {
            "number": NUMBER,
            "state": "OPEN",
            "author": {"login": "worker"},
            "baseRefName": pc.CFG.branch,
            "isCrossRepository": False,
            "headRefName": "feature",
            "headRefOid": "head-1",
            "labels": [],
        }
        pc.set_state(NUMBER, status="NEEDS-PERSON", why="approval withdrawn")
        ctx = shared_context(pc, authority, row, [])

        with mock.patch.object(pc, "label_events", LABEL_EVENTS):
            with mock.patch.object(
                pc,
                "sh",
                return_value=SimpleNamespace(
                    returncode=0,
                    stdout=f"unlabeled\t{LABEL}\t2030-03-17T17:46:40.200Z\n",
                ),
            ):
                self.assertFalse(
                    shared_steps._pr_is_candidate(ctx, row),
                    "a removal at 200 ms must not release a park at 500 ms",
                )

            with mock.patch.object(
                pc,
                "sh",
                return_value=SimpleNamespace(
                    returncode=0,
                    stdout=f"unlabeled\t{LABEL}\t2030-03-17T17:46:40.800Z\n",
                ),
            ):
                self.assertTrue(
                    shared_steps._pr_is_candidate(ctx, row),
                    "a removal at 800 ms must release a park at 500 ms",
                )


if __name__ == "__main__":
    raise SystemExit(unittest.main(verbosity=2))
