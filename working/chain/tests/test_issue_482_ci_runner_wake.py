"""Runnerless required CI gets one retry, and green CI wakes a same-head CI-RED PR."""

import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
_IMPORT_TMP = tempfile.TemporaryDirectory(prefix="issue-482-import-")
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = _IMPORT_TMP.name
os.environ["PR_CHAIN_WT_ROOT"] = str(Path(os.environ["KIT_WORK"]) / "wt")
sys.path.insert(0, str(ROOT / "chain"))
import chain_steps
import shared_steps
from shared_authority import ClaimLifecycle, ResourceIdentity, ResourceKind

loader = importlib.machinery.SourceFileLoader("issue_482_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
__import__("gh_legacy").legacy(pc)

PR = 482
HEAD = "a" * 40
RUN_ID = "49349231497"
JOB_ID = "151876825132"
DETAILS = f"https://github.com/example-org/example-repo/actions/runs/{RUN_ID}/job/{JOB_ID}"


class CiRunnerRetryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="issue-482-")
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.old = {name: getattr(pc, name) for name in ("WORK", "LEDGER", "REPO", "DRY", "log")}
        self.addCleanup(lambda: [setattr(pc, name, value) for name, value in self.old.items()])
        pc.WORK = self.work
        pc.LEDGER = self.work / "ledger.jsonl"
        pc.REPO = "example-org/example-repo"
        pc.DRY = False
        pc.log = lambda _message: None

    def test_runnerless_aggregate_is_retried_and_waited_before_ci_red(self):
        red = [{"name": "ci/tests", "conclusion": "FAILURE", "detailsUrl": DETAILS}]
        green = [{"name": "ci/tests", "conclusion": "SUCCESS"}]
        def info(rollup):
            return {"headRefOid": HEAD, "statusCheckRollup": rollup}

        pc.pr_checks = Mock(side_effect=[info(red), info(red), info(green)])
        pc.kit.CHECKS = ("ci/tests",)
        pc.later_owned = lambda _check: False
        jobs = [
            {"id": int(JOB_ID), "name": "ci/tests", "conclusion": "failure",
             "runner_id": 1001, "runner_name": "GitHub Actions 1001",
             "steps": [{"name": "Fail unless every required test job passed", "conclusion": "failure"}]},
            {"id": 151865560647, "name": "ci/agent-shell-sandbox-macos", "conclusion": "cancelled",
             "runner_id": 0, "runner_name": "", "labels": ["macos-15"], "steps": []},
            {"id": 151865560199, "name": "ci/tests (unit)", "conclusion": "success",
             "runner_id": 1003, "runner_name": "GitHub Actions 1003",
             "steps": [{"name": "Run unit tests", "conclusion": "success"}]},
        ]

        def api(*args):
            endpoint = args[1]
            if endpoint.endswith(f"/actions/runs/{RUN_ID}/jobs?per_page=100"):
                return {"jobs": jobs}
            if endpoint.endswith(f"/actions/runs/{RUN_ID}"):
                return {"run_attempt": 1, "status": "completed"}
            raise AssertionError(args)

        pc.gh_json = api
        reruns = []

        def sh(*args, **_kwargs):
            reruns.append(args)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        pc.sh = sh
        waits = Mock(side_effect=["RED ci/tests", "GREEN", "GREEN"])
        pc.wait_ci = waits
        ctx = SimpleNamespace(pc=pc, pr=PR, head=HEAD, counts={"land_laps": 0})

        with patch.object(pc.time, "sleep", lambda _seconds: None):
            result = chain_steps.wait_ci(ctx, {})

        self.assertEqual(result, "green")
        self.assertEqual(sum(call[:3] == ("gh", "run", "rerun") for call in reruns), 1)
        self.assertGreaterEqual(waits.call_count, 2)
        state = json.loads(pc.state_path(PR).read_text())
        self.assertIn(HEAD, state["ci_reruns"])


class CiRedWakeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="issue-482-wake-")
        self.addCleanup(self.tmp.cleanup)
        state_path = Path(self.tmp.name) / "STATE.json"
        state_path.write_text(json.dumps({"status": "CI-RED", "head": HEAD}))
        self.resource = ResourceIdentity("example-org/example-repo", ResourceKind.PR, PR)
        self.snapshot = SimpleNamespace(
            record=SimpleNamespace(
                resource=self.resource,
                lifecycle=ClaimLifecycle.WAITING,
                generation="parked-generation",
                wake_condition="status:CI-RED",
                pending_effect=None,
                checkpoint_oid=None,
            ),
            oid="parked-oid",
        )
        authority = SimpleNamespace(read=Mock(return_value=self.snapshot))
        self.pc = SimpleNamespace(
            REPO="example-org/example-repo",
            state_path=lambda _number: state_path,
            pr_info=Mock(return_value={"state": "OPEN", "headRefOid": HEAD}),
            branch_head=lambda info: info["headRefOid"],
            ci_pending=Mock(return_value=False),
            ci_red=Mock(return_value=[]),
        )
        self.ctx = SimpleNamespace(
            pc=self.pc,
            shared=SimpleNamespace(authority=authority),
            external_entry="auto",
            external_context={},
        )

    def test_same_head_ci_red_becomes_available_when_required_checks_are_green(self):
        row = {"number": PR}
        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=None):
            self.assertEqual(shared_steps._first_available(self.ctx, "pr", [row]), row)

    def test_same_head_ci_red_stays_parked_while_required_ci_is_red(self):
        self.pc.ci_red.return_value = [{"name": "ci/tests"}]
        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=None):
            self.assertIsNone(shared_steps._first_available(self.ctx, "pr", [{"number": PR}]))


if __name__ == "__main__":
    unittest.main()
