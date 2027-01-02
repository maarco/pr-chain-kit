"""Required check outcomes settle consistently across review, landing, and the standalone check helper."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
sys.path.insert(0, str(ROOT / "chain"))
loader = importlib.machinery.SourceFileLoader("ci_status_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
__import__("gh_legacy").legacy(pc)
import chain_steps


def check(name, result, *, state=None, started=None, created=None, url=""):
    row = {"name": name}
    if result is not None:
        row["conclusion"] = result
    if state is not None:
        row["state"] = state
    if started is not None:
        row["startedAt"] = started
    if created is not None:
        row["createdAt"] = created
    if url:
        row["detailsUrl"] = url
    return row


class FakeTime:
    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class CiStatusOutcomes(unittest.TestCase):
    def setUp(self):
        self.checks = patch.object(pc.kit, "CHECKS", ("required-a", "required-b"))
        self.checks.start()
        self.addCleanup(self.checks.stop)

    def test_shared_result_sets_and_unambiguous_newest_run(self):
        self.assertEqual(pc.kit.PASSING_RESULTS, ("SUCCESS", "SKIPPED", "NEUTRAL"))
        self.assertIn("ACTION_REQUIRED", pc.kit.RED_RESULTS)
        self.assertIn("STARTUP_FAILURE", pc.kit.RED_RESULTS)
        rollup = [check("required-a", "FAILURE", started="2026-12-01T00:00:00Z"),
                  check("required-a", "SUCCESS", started="2026-12-02T00:00:00Z")]
        self.assertEqual(pc.kit.check_results(rollup)["required-a"], "SUCCESS")
        self.assertEqual(pc.kit.latest_checks(rollup)["required-a"], rollup[-1])

    def test_queued_or_unordered_rerun_cannot_use_old_green_or_cancellation(self):
        for previous in ("SUCCESS", "CANCELLED"):
            with self.subTest(previous=previous):
                rollup = [check("required-a", previous, started="2026-12-01T00:00:00Z"),
                          check("required-a", None, state="QUEUED")]
                self.assertEqual(pc.kit.check_results(rollup)["required-a"], "PENDING")
                self.assertIsNone(pc.kit.latest_checks(rollup)["required-a"])

    def test_tied_passing_results_settle_but_mixed_gate_outcomes_wait(self):
        passing = [check("required-a", "SUCCESS", started="2026-12-01T00:00:00Z"),
                   check("required-a", "NEUTRAL", started="2026-12-01T00:00:00Z")]
        self.assertIn(pc.kit.check_results(passing)["required-a"], pc.kit.PASSING_RESULTS)
        mixed = [check("required-a", "SUCCESS", started="2026-12-01T00:00:00Z"),
                 check("required-a", "FAILURE")]
        self.assertEqual(pc.kit.check_results(mixed)["required-a"], "PENDING")

    def test_distinct_identified_same_name_runs_cannot_hide_a_red_job(self):
        failed = check("required-a", "FAILURE", started="2026-12-01T00:00:00Z")
        failed.update(__typename="CheckRun", databaseId=11)
        passed = check("required-a", "SUCCESS", started="2026-12-02T00:00:00Z")
        passed.update(__typename="CheckRun", databaseId=22)
        self.assertEqual(pc.kit.check_results([failed, passed])["required-a"], "FAILURE")
        self.assertEqual(pc.kit.latest_checks([failed, passed])["required-a"], failed)

        rerun_pass = check("required-a", "SUCCESS", started="2026-12-02T00:00:00Z")
        rerun_pass.update(__typename="CheckRun", databaseId=11)
        self.assertEqual(pc.kit.check_results([failed, rerun_pass])["required-a"], "SUCCESS")

    def test_ci_pending_uses_configured_checks_and_accepts_skipped_neutral(self):
        rollup = [check("required-a", "SKIPPED"), check("required-b", "NEUTRAL"),
                  check("optional", None, state="IN_PROGRESS")]
        with patch.object(pc, "DRY", False), patch.object(pc, "pr_checks", return_value={
                "headRefOid": "head", "statusCheckRollup": rollup}):
            self.assertFalse(pc.ci_pending(7, "head"))

    def test_ci_pending_releases_absent_checks_after_other_checks_end(self):
        for head, rollup, pending in (("head", [check("optional", "SUCCESS")], False),
                                      ("head", [check("required-a", None, state="IN_PROGRESS")], True),
                                      ("head", [check("required-a", "SUCCESS", started="2026-12-01T00:00:00Z"),
                                                 check("required-a", None, state="QUEUED")], True),
                                      ("new-head", [check("required-a", "SUCCESS"), check("required-b", "SUCCESS")], True)):
            with self.subTest(head=head, rollup=rollup), patch.object(pc, "DRY", False), \
                    patch.object(pc, "pr_checks", return_value={"headRefOid": head, "statusCheckRollup": rollup}):
                self.assertEqual(pc.ci_pending(7, "head"), pending)

    def test_landing_status_waits_for_the_one_time_cancelled_check_rerun(self):
        rollup = [check("required-a", "CANCELLED")]
        with patch.object(pc.kit, "CHECKS", ("required-a",)), patch.object(pc, "DRY", False), \
                patch.object(pc, "pr_checks", return_value={"headRefOid": "head", "statusCheckRollup": rollup}), \
                patch.object(pc, "rerun_cancelled", return_value=True):
            self.assertEqual(pc.ci_landing_status(7, "head"), ("pending", ["required-a"]))

    def test_ci_red_uses_newest_configured_failure_and_excludes_cancellation(self):
        with patch.object(pc, "DRY", False), patch.object(pc, "later_owned", return_value=False):
            with patch.object(pc, "pr_checks", return_value={
                    "headRefOid": "head", "statusCheckRollup": [
                        check("required-a", "FAILURE", started="2026-12-01T00:00:00Z"),
                        check("required-a", "SUCCESS", started="2026-12-02T00:00:00Z"),
                        check("optional", "ACTION_REQUIRED"),
                    ]}):
                self.assertEqual(pc.ci_red(7, "head"), [])
            for result in ("ACTION_REQUIRED", "STARTUP_FAILURE"):
                with self.subTest(result=result), patch.object(pc, "pr_checks", return_value={
                        "headRefOid": "head", "statusCheckRollup": [check("required-a", result)]}):
                    self.assertEqual([row["conclusion"] for row in pc.ci_red(7, "head")], [result])
            with patch.object(pc, "pr_checks", return_value={
                    "headRefOid": "head", "statusCheckRollup": [check("required-a", "CANCELLED")] } ):
                self.assertEqual(pc.ci_red(7, "head"), [])

    def test_cancelled_required_run_is_rerun_once_at_its_newest_run(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            focus = work / "focus.json"
            focus.write_text("[7]")
            rollup = [check("required-a", "CANCELLED", started="2026-12-01T00:00:00Z",
                            url="https://github.com/o/r/actions/runs/77/job/1"),
                      check("required-a", "SUCCESS", started="2026-12-02T00:00:00Z"),
                      check("required-b", "SUCCESS")]
            latest_cancelled = [check("required-a", "CANCELLED", started="2026-12-03T00:00:00Z",
                                      url="https://github.com/o/r/actions/runs/88/job/1"),
                                check("required-b", "SUCCESS")]
            calls = []
            proc = types.SimpleNamespace(returncode=0, stdout="", stderr="")
            with patch.object(pc, "WORK", work), patch.object(pc, "FOCUS", focus), \
                    patch.object(pc, "LIM", dict(pc.LIM, prs_at_once=1)), patch.object(pc, "DRY", False), \
                    patch.object(pc, "ledger"), patch.object(pc, "log"), \
                    patch.object(pc, "sh", side_effect=lambda *args, **kwargs: (calls.append(args), proc)[1]), \
                    patch.object(pc, "pr_checks", return_value={"headRefOid": "head", "statusCheckRollup": rollup}):
                self.assertFalse(pc.ci_pending(7, "head"))
            self.assertEqual(calls, [])  # a superseded cancelled attempt is not rerun

            with patch.object(pc, "WORK", work), patch.object(pc, "FOCUS", focus), \
                    patch.object(pc, "LIM", dict(pc.LIM, prs_at_once=1)), patch.object(pc, "DRY", False), \
                    patch.object(pc, "ledger"), patch.object(pc, "log"), \
                    patch.object(pc, "gh_json", return_value={"status": "completed", "conclusion": "cancelled"}) as read_run, \
                    patch.object(pc, "sh", side_effect=lambda *args, **kwargs: (calls.append(args), proc)[1]), \
                    patch.object(pc, "pr_checks", return_value={"headRefOid": "head", "statusCheckRollup": latest_cancelled}):
                self.assertTrue(pc.ci_pending(7, "head"))
                self.assertFalse(pc.ci_pending(7, "head"))
            read_run.assert_called_once_with("api", f"repos/{pc.REPO}/actions/runs/88")
            self.assertEqual([args[3] for args in calls], ["88"])

    def test_wait_ci_classifies_pass_red_pending_unreadable_and_head_moved(self):
        pass_rows = [check("required-a", "SKIPPED"), check("required-b", "NEUTRAL")]
        with patch.object(pc, "DRY", False), patch.object(pc, "pr_checks", return_value={
                "headRefOid": "head", "statusCheckRollup": pass_rows}):
            self.assertEqual(pc.wait_ci(7, "head"), "GREEN")

        for result in ("ACTION_REQUIRED", "STARTUP_FAILURE"):
            with self.subTest(result=result), patch.object(pc, "DRY", False), patch.object(pc, "pr_checks", return_value={
                    "headRefOid": "head", "statusCheckRollup": [check("required-a", result)]}):
                self.assertEqual(pc.wait_ci(7, "head"), "RED required-a")

        for bad_read in (False, True):
            fake_time = FakeTime()
            with self.subTest(bad_read=bad_read), patch.object(pc, "DRY", False), \
                    patch.object(pc, "time", fake_time), \
                    patch.object(pc, "pr_checks", side_effect=RuntimeError("unreadable") if bad_read else None,
                                 return_value={"headRefOid": "head", "statusCheckRollup": [
                                     check("required-a", None, state="IN_PROGRESS")]}):
                self.assertEqual(pc.wait_ci(7, "head", minutes=0.01), "TIMEOUT")

        with patch.object(pc, "DRY", False), patch.object(pc, "pr_checks", return_value={
                "headRefOid": "new-head", "statusCheckRollup": pass_rows}):
            self.assertEqual(pc.wait_ci(7, "head"), "HEAD-MOVED")

    def test_shared_review_ci_checkpoint_uses_the_folded_head(self):
        import shared_steps

        saved = {}
        pc_stub = types.SimpleNamespace(
            DRY=False, ci_pending=lambda _pr, head: head == "folded-head",
            pr_info=lambda _pr: {}, branch_head=lambda _info: "folded-head",
            set_state=lambda _pr, **state: saved.update(state),
            time=types.SimpleNamespace(time=lambda: 123.0),
        )
        ctx = types.SimpleNamespace(
            pc=pc_stub, pr=7, head="previous-head", first_head="previous-head", st0={},
            prev_key=None, counts={"rounds": 1}, node="ci_pending",
            shared=types.SimpleNamespace(owner=None),
        )
        self.assertEqual(chain_steps.ci_pending_review(ctx, {}), "pending")
        with patch.object(shared_steps, "_safe_saved_state", return_value=saved):
            checkpoint = shared_steps._checkpoint_workflow_state(ctx)
        self.assertEqual(checkpoint["head"], "folded-head")
        self.assertEqual(checkpoint["saved_state"]["head"], checkpoint["head"])

    def test_shared_review_step_parks_an_unreadable_ci_read(self):
        saved = []
        pc_stub = types.SimpleNamespace(
            DRY=False,
            ci_pending=lambda *_args: (_ for _ in ()).throw(RuntimeError("status unavailable")),
            pr_info=lambda _pr: {}, branch_head=lambda _info: "head",
            set_state=lambda _pr, **kwargs: saved.append(kwargs),
            time=types.SimpleNamespace(time=lambda: 123.0),
        )
        ctx = types.SimpleNamespace(pc=pc_stub, pr=7, st0={}, prev_key=None, counts={"rounds": 2})
        self.assertEqual(chain_steps.ci_pending_review(ctx, {}), "pending")
        self.assertIn("unreadable", ctx.why)
        self.assertEqual(saved[0]["ci_wait_at"], {"head": 123.0})


if __name__ == "__main__":
    unittest.main()
