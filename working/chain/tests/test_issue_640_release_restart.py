"""#640: a PR parked NEEDS-PERSON, POLICY-HOLD or retry-capped is picked again when the person-held release happens.

Each test starts at a board action (Allow More Runs, Reset Retries) or at a label removal, then runs the real selection
(shared_steps._pr_is_candidate), the real claim wake (shared_steps._wake_satisfied) and the real run start
(chain_steps.start_run, then lift_or_release). GitHub is a fake: a label set and PR rows built from it. No gh, no network.
"""
import fixture_config
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
from shared_authority import ClaimLifecycle, ResourceIdentity, ResourceKind

WORK = pathlib.Path(tempfile.mkdtemp(prefix="release640--"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", loader))
loader.exec_module(bd)
bd.WORK = WORK
pc = bd._chain_mod()
pc.LEDGER = WORK / "ledger.jsonl"
shared = pc.chain_engine.shared_steps
steps = pc.chain_engine.chain_steps
LABEL = pc.NEEDS_PERSON_LABEL
HEAD, NEW_HEAD = "a" * 40, "b" * 40
CAP_WHY = "total agent-run cap reached (24 of 24 across all runs and heads); repeated findings: none recorded"
PLATFORM_WHY = "CI failed only on an unsupported platform"
SELECTED = {"kind": "pr", "number": 7, "requested": False}


class FakeGitHub:
    def __init__(self):
        self.labels = {7: set()}

    def write(self, args):  # the board's gh_write: label edits only
        n = int(args[2])
        if "--remove-label" in args:
            self.labels.setdefault(n, set()).discard(args[args.index("--remove-label") + 1])
        if "--add-label" in args:
            self.labels.setdefault(n, set()).add(args[args.index("--add-label") + 1])

    def row(self, head=HEAD):
        return {"number": 7, "state": "OPEN", "author": {"login": "sample"}, "baseRefName": pc.CFG.branch,
                "isCrossRepository": False, "headRefName": "feat/7", "headRefOid": head,
                "labels": [{"name": name} for name in sorted(self.labels[7])]}


def save_state(**fields):
    folder = WORK / "prs" / "7"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "STATE.json").write_text(json.dumps(fields))


def load_state():
    return json.loads((WORK / "prs" / "7" / "STATE.json").read_text())


def write_ledger(*rows):
    (WORK / "ledger.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def agent_rows(count):
    return [{"pr": 7, "stage": "agent", "role": "fix"} for _ in range(count)]


def snapshot(condition, reason):
    record = SimpleNamespace(
        resource=ResourceIdentity(pc.REPO, ResourceKind.PR, 7),
        lifecycle=ClaimLifecycle.WAITING, generation="gen-1", environment_id="env-1",
        wake_condition=condition, park_reason=reason, wake_updated_at_utc_ms=None,
        checkpoint_oid="cp-1", pending_effect=None, handoff_status=None,
    )
    return SimpleNamespace(record=record, oid="snap-1")


class ReleaseRestartTest(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(WORK / "prs", ignore_errors=True)
        (WORK / "ledger.jsonl").unlink(missing_ok=True)
        self.gh = FakeGitHub()
        self.ctx = SimpleNamespace(pc=pc, pr=7, node=None, external_entry="resume", shared=SimpleNamespace(config={}, workflow={}),
                                   a=SimpleNamespace(), info=None, first_head=None, st0={}, prev={})
        limits = dict(pc.LIM)
        self.addCleanup(pc.LIM.update, limits)
        pc.LIM["max_agent_runs_per_pr"] = 24
        for patch in (
            mock.patch.object(pc, "is_our_author", return_value=True),
            mock.patch.object(pc, "exclusion", return_value=None),
            mock.patch.object(pc, "batch_pr_reason", return_value=None),
            mock.patch.object(pc, "pr_info", side_effect=lambda _n, fresh=False, **_kw: self.gh.row()),
            mock.patch.object(pc, "branch_head", side_effect=lambda info: info["headRefOid"]),
            mock.patch.object(pc, "chain_label"),
            mock.patch.object(shared, "_read_remote_checkpoint", return_value=None),
            mock.patch.object(bd, "gh_write", side_effect=self.gh.write),
            mock.patch.object(bd, "gh_save", return_value=None),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_cap_park_restarts_after_allow_more_runs(self):
        save_state(status="NEEDS-PERSON", why=CAP_WHY, head=HEAD, chain_label="", retries={HEAD: 1}, rest_total=2)
        write_ledger(*agent_rows(24))
        self.gh.labels[7] = {LABEL}
        self.assertFalse(shared._pr_is_candidate(self.ctx, self.gh.row()), "parked and labelled: not picked")
        status, body = bd.allow_runs(7, {"more": 6})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.gh.labels[7], set(), "the board removed the label")
        self.assertTrue(shared._pr_is_candidate(self.ctx, self.gh.row()), "after Allow More Runs the selection picks the PR")
        self.assertEqual(shared._wake_satisfied(self.ctx, SELECTED, snapshot("status:NEEDS-PERSON", CAP_WHY)), (True, True),
                         "the claim wakes")
        self.assertEqual(steps.start_run(self.ctx, None), "ok")
        self.assertEqual(load_state()["status"], "running", "the run started")
        self.ctx.first_head = HEAD
        steps.lift_or_release(self.ctx, None)
        self.assertEqual(load_state().get("retries"), {}, "per-run counters start over")

    def test_cap_park_needs_a_grant_and_the_label_off(self):
        save_state(status="NEEDS-PERSON", why=CAP_WHY, head=HEAD, chain_label="")
        write_ledger(*agent_rows(24))
        self.assertFalse(shared._pr_is_candidate(self.ctx, self.gh.row()), "no grant: the count is at the cap")
        write_ledger(*agent_rows(24), {"pr": 7, "stage": "agent-runs-granted", "cap": 30})
        self.gh.labels[7] = {LABEL}
        self.assertFalse(shared._pr_is_candidate(self.ctx, self.gh.row()), "a grant with the label still on: not picked")
        self.gh.labels[7] = set()
        self.assertTrue(shared._pr_is_candidate(self.ctx, self.gh.row()), "a grant and the label off: picked")

    def test_cap_park_restarts_under_a_higher_configured_limit(self):
        save_state(status="NEEDS-PERSON", why=CAP_WHY, head=HEAD, chain_label="")
        write_ledger(*agent_rows(24))
        pc.LIM["max_agent_runs_per_pr"] = 30
        self.assertTrue(shared._pr_is_candidate(self.ctx, self.gh.row()), "24 runs under a limit of 30")

    def test_label_park_restarts_when_a_person_removes_the_label(self):
        save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD, chain_label=LABEL, retries={})
        self.gh.labels[7] = {LABEL}
        self.assertFalse(shared._pr_is_candidate(self.ctx, self.gh.row()), "label on: not picked")
        self.gh.labels[7] = set()
        self.assertTrue(shared._pr_is_candidate(self.ctx, self.gh.row()), "label removed: picked")
        self.assertEqual(shared._wake_satisfied(self.ctx, SELECTED, snapshot("status:NEEDS-PERSON", PLATFORM_WHY)), (True, True))

    def test_label_park_without_a_record_stays_parked(self):
        save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD, chain_label="")
        self.gh.labels[7] = set()
        self.assertFalse(shared._pr_is_candidate(self.ctx, self.gh.row()), "the chain never recorded that it applied the label")

    def test_unreadable_labels_never_release(self):
        save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD, chain_label=LABEL)
        row = self.gh.row()
        del row["labels"]
        self.assertFalse(shared._pr_is_candidate(self.ctx, row), "no label list on the row")
        with mock.patch.object(pc, "pr_info", side_effect=RuntimeError("GitHub unavailable")):
            self.assertEqual(shared._wake_satisfied(self.ctx, SELECTED, snapshot("status:NEEDS-PERSON", PLATFORM_WHY)), (True, False))

    def test_policy_hold_restarts_when_a_person_removes_the_label(self):
        why = "PR body declares a hold"
        save_state(status="POLICY-HOLD", why=why, head=HEAD, chain_label=LABEL)
        self.gh.labels[7] = {LABEL}
        self.assertFalse(shared._pr_is_candidate(self.ctx, self.gh.row()), "label on: not picked")
        self.gh.labels[7] = set()
        self.assertTrue(shared._pr_is_candidate(self.ctx, self.gh.row()), "label removed: picked")
        self.assertEqual(shared._wake_satisfied(self.ctx, SELECTED, snapshot("status:POLICY-HOLD", why)), (True, True))

    def test_reset_retries_restarts_the_capped_head(self):
        self.assertIn("CI-RED", pc.RETRYABLE)
        save_state(status="CI-RED", why="required checks red", head=HEAD, chain_label=LABEL, retries={HEAD: pc.RETRY_CAP})
        self.gh.labels[7] = {LABEL}
        status, body = bd.reset_retries(7, {"head": HEAD})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.gh.labels[7], set())
        self.assertTrue(shared._pr_is_candidate(self.ctx, self.gh.row()), "after Reset Retries the selection picks the PR")
        self.assertEqual(shared._wake_satisfied(self.ctx, SELECTED, snapshot("status:CI-RED", "required checks red")), (True, True))

    @unittest.expectedFailure  # known gap, tracked in #576: remove this decorator when a new push lifts STUCK in claims mode
    def test_stuck_restarts_after_a_new_push(self):
        save_state(status="STUCK", why="same area failed", head=HEAD, chain_label="", stuck_head=HEAD)
        self.assertTrue(shared._pr_is_candidate(self.ctx, self.gh.row(head=NEW_HEAD)))

    def test_allow_more_runs_does_not_promise_the_next_lap(self):
        save_state(status="NEEDS-PERSON", why=CAP_WHY, head=HEAD, chain_label="")
        write_ledger(*agent_rows(24))
        self.gh.labels[7] = {LABEL}
        status, body = bd.allow_runs(7, {"more": 6})
        self.assertEqual(status, 200, body)
        self.assertNotIn("next lap starts it", body["saved"])


if __name__ == "__main__":
    unittest.main()
