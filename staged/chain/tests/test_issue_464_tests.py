"""#464: fast proofs for the bin/pr-chain resume and batch-preflight changes.

test_batch_land.py covers the same cases, but it skips itself on macOS and takes about a minute on Linux (more than ten on macOS when forced). Every check here
fails on origin/main's bin/pr-chain. Stubs follow test_issue_426_shared_resume_merged.py: a throwaway state folder,
no GitHub, no git. A gh that always fails sits first on PATH.
"""
import atexit
import contextlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import fixture_config  # puts chain/ on sys.path

ROOT = Path(__file__).resolve().parents[2]
GATE, MOVED = "b" * 40, "c" * 40  # the approved head, and a head pushed after the approval
HEADS = {1: "1" * 40, 2: "2" * 40}

NOGH = Path(tempfile.mkdtemp(prefix="issue464-tests-nogh-"))
atexit.register(shutil.rmtree, NOGH, True)
(NOGH / "gh").write_text("#!/bin/sh\necho 'gh is stubbed in tests' >&2\nexit 1\n")
(NOGH / "gh").chmod(0o755)
os.environ["PATH"] = f"{NOGH}{os.pathsep}{os.environ.get('PATH', '')}"

os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue464_tests_chain", str(ROOT / "bin" / "pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


def claim(wake, owned):
    """A WAITING shared claim parked at `wake`, owned by the branch ref `owned` (chain/ is on sys.path by now)."""
    from shared_authority import ClaimLifecycle

    return (ClaimLifecycle.WAITING, wake, owned)


def pr_row(number=41, *, head=GATE, **over):
    """A PR as pr_info() reports it: open, approved, into main, by a configured author."""
    row = {"number": number, "state": "OPEN", "isDraft": False, "headRefName": f"fix/{number}", "headRefOid": head,
           "baseRefName": "main", "author": {"login": "controller"}, "labels": [], "reviewDecision": "APPROVED"}
    row.update(over)
    return row


class FakeAuthority:
    """The shared claim of each PR: number -> (lifecycle, wake_condition, owned branch ref)."""

    def __init__(self, claims):
        self.claims = claims

    def read(self, resource):
        lifecycle, wake, owned = self.claims[resource.number]
        record = types.SimpleNamespace(lifecycle=lifecycle, wake_condition=wake, pending_effect=None, owned_branch_ref=owned)
        return types.SimpleNamespace(record=record)


def fake_exclusion(reason):
    """pc.exclusion() that answers `reason` (None: not excluded)."""
    return lambda *_args, **_kwargs: reason


class FakeOpenPRs:
    """gh_client(): the open pull requests the batch step reads."""

    def __init__(self, rows):
        self.rows = rows

    def prs(self, **_kw):
        return list(self.rows)


class Issue464Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="issue464-tests-")
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name) / "work"
        self.work.mkdir()
        self.chain_calls, self.engine_calls = [], []
        self.remote, self.info = [], {}
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        shared = pc.chain_engine.shared_steps

        def run_chain(number, _a, *, approved=None, entry=None, context=None):
            self.chain_calls.append((number, approved, entry))
            return "IDLE"

        def engine_run(_globals, number, *_args, **_kw):
            self.engine_calls.append(number)
            return "IDLE"

        self.patch(pc, "WORK", self.work)
        self.patch(pc, "STOPFILE", self.work / "STOP")
        self.patch(pc, "DRY", False)
        self.patch(pc.CFG, "land_mode", "pr")
        self.patch(pc, "SHARED_OWNER", None)
        self.patch(pc, "SHARED_BATCH_PUBLISHER", None)
        self.patch(pc.config, "SHARED_CONFIG", {})
        for name in ("log", "ledger", "chain_label", "cleanup_pr"):
            self.patch(pc, name, lambda *_a, **_k: None)
        self.patch(pc, "exclusion", lambda *_a, **_k: None)
        self.patch(pc, "branch_head", lambda info: info["headRefOid"])
        self.patch(pc, "pr_info", lambda _number, **_kw: dict(self.info))
        self.patch(pc, "run_chain", run_chain)
        self.patch(pc.chain_engine, "run", engine_run)
        self.patch(shared, "init", lambda _probe: None)
        self.patch(shared, "remote_resume_candidates", lambda _probe: list(self.remote))

    def patch(self, target, name, value):
        self.stack.enter_context(patch.object(target, name, value))

    def write_local(self, number, state):
        path = self.work / "prs" / str(number) / "STATE.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state))
        return path

    def resume(self, number, local, remote, info):
        """One shared resume pass for `number`: `local` is its STATE.json, `remote` the shared candidate's saved
        state, `info` what GitHub reports. Returns (results, STATE.json after the pass)."""
        self.write_local(number, local)
        self.remote, self.info = [(number, remote)], info
        results = pc.shared_resume_all(types.SimpleNamespace())
        after = json.loads((self.work / "prs" / str(number) / "STATE.json").read_text())
        return results, after

    def use_batch(self, rows):
        """Batch mode over the open pull requests `rows`; member state comes from the shared claims."""
        self.patch(pc.CFG, "land_mode", "batch")
        self.patch(pc.CFG, "branch", "main")
        self.patch(pc, "gh_client", lambda: FakeOpenPRs(rows))
        self.patch(pc, "_shared_batch_latest_info", lambda number: pr_row(number, head=HEADS[number]))
        self.patch(pc, "_shared_batch_gate_state",
                   lambda _a, _r, _s, number, _info: {"status": "BATCH-READY", "gate_head": HEADS[number]})

    # PR mode: a BATCH-READY PR resumes through shared_resume_all (bin/pr-chain, the per-PR branch).

    def test_pr_mode_batch_ready_resumes_through_the_chain_with_its_saved_approval(self):
        local = {"status": "BATCH-READY", "gate_head": GATE, "local_only": "kept"}
        remote = {"status": "BATCH-READY", "gate_head": GATE, "reviewer": "review, audit"}
        results, _ = self.resume(41, local, remote, pr_row(head=GATE))
        self.assertEqual(self.engine_calls, [], "PR mode must not resume a BATCH-READY PR through the old per-PR path")
        self.assertEqual(len(self.chain_calls), 1, self.chain_calls)
        number, approved, entry = self.chain_calls[0]
        self.assertEqual((number, entry), (41, "resume"))
        self.assertEqual(approved.get("gate_head"), GATE, "the saved gate approval must reach the chain")
        self.assertEqual(approved.get("local_only"), "kept", "local gate metadata must survive the remote merge")
        self.assertEqual(results, [(41, "IDLE")])

    def test_pr_mode_moved_head_restarts_the_chain_without_the_saved_approval(self):
        state = {"status": "BATCH-READY", "gate_head": GATE}
        results, _ = self.resume(41, dict(state), dict(state), pr_row(head=MOVED))
        self.assertEqual(self.engine_calls, [])
        self.assertEqual(self.chain_calls, [(41, None, "resume")], "a moved head must not carry the approval")
        self.assertEqual(results, [(41, "IDLE")])

    def test_pr_mode_withdrawn_approval_waits_at_needs_person_without_a_chain(self):
        cases = {
            "draft": ({}, {"isDraft": True}, "draft"),
            "changes requested": ({}, {"reviewDecision": "CHANGES_REQUESTED"}, "changes requested"),
            "approval dismissed": ({}, {"reviewDecision": "REVIEW_REQUIRED"}, "approval dismissed"),
            "hold label": ({}, {"labels": [{"name": "hold"}]}, "label hold"),
            "human gate label removed": ({"gate_at": "2026-12-17T00:00:00Z"}, {},
                                         f"the {pc.HUMAN_LABEL} label was removed"),
        }
        for name, (extra, change, reason) in cases.items():
            with self.subTest(name):
                self.chain_calls.clear()
                self.engine_calls.clear()
                state = {"status": "BATCH-READY", "gate_head": GATE, **extra}
                _, after = self.resume(41, dict(state), dict(state), pr_row(head=GATE, **change))
                self.assertEqual(self.chain_calls, [], "a withdrawn approval must not start a chain")
                self.assertEqual(self.engine_calls, [])
                self.assertEqual(after.get("status"), "NEEDS-PERSON")
                self.assertIn("approval withdrawn after BATCH-READY", json.dumps(after))
                self.assertIn(reason, json.dumps(after))

    # Batch mode: the preflight hands member checks to the batch body; a member that left is dropped, not fatal.

    def test_batch_preflight_leaves_member_checks_to_the_batch_body(self):
        self.patch(pc.CFG, "land_mode", "batch")
        self.patch(pc, "_shared_batch_manifest", lambda *_a: {"saved_state": {"gate_head": GATE}})
        self.patch(pc, "is_our_author", lambda _login: True)
        cases = {
            "head moved": (pr_row(head=MOVED), None),
            "draft": (pr_row(isDraft=True), None),
            "retargeted off main": (pr_row(baseRefName="release/1"), None),
            "excluded": (pr_row(), "held in exclude.txt"),
            "changes requested": (pr_row(reviewDecision="CHANGES_REQUESTED"), None),
        }
        for name, (info, excluded) in cases.items():
            with self.subTest(name):
                with patch.object(pc, "exclusion", fake_exclusion(excluded)):
                    state = pc._shared_batch_gate_state(None, None, None, 41, info)
                self.assertEqual(state.get("gate_head"), GATE)
                self.assertEqual(state.get("status"), "BATCH-READY")

    def test_batch_member_whose_remote_claim_left_ready_is_dropped_and_its_cache_reconciled(self):
        self.use_batch([pr_row(1, head=HEADS[1]), pr_row(2, head=HEADS[2])])
        self.write_local(1, {"status": "BATCH-READY", "gate_head": HEADS[1]})
        self.write_local(2, {"status": "BATCH-READY", "gate_head": HEADS[2]})
        authority = FakeAuthority({
            1: claim("status:RESTING", "refs/heads/fix/1"),
            2: claim("status:BATCH-READY", "refs/heads/fix/2"),
        })
        members = pc._shared_batch_open_members(authority, {"pr": 900, "heads": {"1": HEADS[1], "2": HEADS[2]}})
        self.assertEqual([member[0] for member in members], [2], "the valid member continues")
        cached = json.loads((self.work / "prs" / "1" / "STATE.json").read_text())
        self.assertEqual(cached.get("status"), "RESTING", "a stale local BATCH-READY must follow the shared claim")

    def test_unwritable_stale_cache_does_not_stop_valid_batch_members(self):
        self.use_batch([pr_row(1, head=HEADS[1]), pr_row(2, head=HEADS[2])])
        self.write_local(1, {"status": "BATCH-READY", "gate_head": HEADS[1]})
        self.write_local(2, {"status": "BATCH-READY", "gate_head": HEADS[2]})
        authority = FakeAuthority({
            1: claim("status:RESTING", "refs/heads/fix/1"),
            2: claim("status:BATCH-READY", "refs/heads/fix/2"),
        })
        with patch.object(pc, "write_json_atomic", side_effect=PermissionError("cache directory denied")):
            members = pc._shared_batch_open_members(
                authority, {"pr": 900, "heads": {"1": HEADS[1], "2": HEADS[2]}}
            )
        self.assertEqual([member[0] for member in members], [2], "a stale cache write failure must not stop valid members")

    def test_batch_whose_only_member_left_ready_returns_no_members_instead_of_raising(self):
        self.use_batch([pr_row(1, head=HEADS[1])])
        self.write_local(1, {"status": "BATCH-READY", "gate_head": HEADS[1]})
        authority = FakeAuthority({1: claim("status:RESTING", "refs/heads/fix/1")})
        members = pc._shared_batch_open_members(authority, {"pr": 900, "heads": {"1": HEADS[1]}})
        self.assertEqual(members, [], "a stored batch whose only member left returns no members")


if __name__ == "__main__":
    unittest.main()
