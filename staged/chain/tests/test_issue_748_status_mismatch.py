"""#748: a waiting claim cannot disagree with the saved PR status."""

import fixture_config
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue748_status_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
shared_steps = pc.chain_engine.shared_steps
sys.path.insert(0, str(ROOT / "chain"))
from shared_authority import ClaimLifecycle, ResourceIdentity, ResourceKind  # noqa: E402

PR = 101
HEAD = "a" * 40


class Issue748StatusMismatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state_file = self.root / "prs" / str(PR) / "STATE.json"
        self.state_file.parent.mkdir(parents=True)
        self.state_file.write_text(json.dumps({"status": "BATCH-READY", "head": HEAD}), encoding="utf-8")
        self.snapshot = SimpleNamespace(
            oid="claim-oid",
            record=SimpleNamespace(
                resource=ResourceIdentity(pc.REPO, ResourceKind.PR, PR),
                lifecycle=ClaimLifecycle.WAITING,
                generation="claim-generation",
                wake_condition="status:RECOVERY-RETRY",
                pending_effect=None,
            ),
        )

    def test_status_reports_mismatched_waiting_claim(self):
        authority = SimpleNamespace(read=Mock(return_value=self.snapshot))
        output = StringIO()
        with (
            patch.object(pc, "WORK", self.root),
            patch.object(pc.config, "SHARED_CONFIG", {"workflow": {}}),
            patch.object(pc, "_shared_batch_authority", return_value=authority),
            patch.object(pc, "github_lines", return_value=[]),
            patch.object(pc, "loop_slot_lines", return_value=[]),
            redirect_stdout(output),
        ):
            pc.cmd_status(None)
        self.assertIn(
            "PR #101 claim waits for status:RECOVERY-RETRY but saved status is BATCH-READY",
            output.getvalue(),
        )

    def test_resume_pass_does_not_wake_mismatched_claim(self):
        remote = SimpleNamespace(
            claim_snapshot=self.snapshot,
            manifest={"workflow_state": {"saved_state": {"status": "BATCH-READY", "head": HEAD}}},
        )
        ctx = SimpleNamespace(
            pc=SimpleNamespace(
                RETRYABLE=("RECOVERY-RETRY",),
                RETRY_CAP=3,
                pr_info=Mock(return_value={"headRefOid": HEAD}),
                branch_head=lambda info: info["headRefOid"],
            ),
            external_entry="resume",
            external_context={},
            shared=SimpleNamespace(),
        )
        with patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
            allowed, satisfied = shared_steps._wake_satisfied(
                ctx, {"kind": "pr", "number": PR, "requested": False}, self.snapshot
            )
        self.assertTrue(allowed)
        self.assertFalse(satisfied)

    def test_start_by_number_does_not_take_mismatched_claim(self):
        ctx = SimpleNamespace(
            pc=SimpleNamespace(
                STOPFILE=self.root / "STOP",
                DRY=False,
                FLOW=pc.FLOW,
                state_path=lambda _number: self.state_file,
            ),
            external_entry="run",
            external_context={"requested_pr": PR},
            shared=SimpleNamespace(),
        )
        selected = {"kind": "pr", "number": PR, "requested": True}

        def route(context, _kind, _number):
            context.shared.pr_snapshot = self.snapshot
            return "ready"

        with (
            patch.object(shared_steps, "_register_environment"),
            patch.object(shared_steps, "_choose", return_value=selected),
            patch.object(shared_steps, "_route_candidate", side_effect=route),
        ):
            outcome = shared_steps.shared_select(ctx, {})

        self.assertEqual(outcome, "build_disabled")
        self.assertIn("saved status is BATCH-READY", ctx.why)

    def test_start_by_number_blocks_a_cleared_status_mismatch(self):
        self.state_file.write_text(json.dumps({"status": None, "head": HEAD}), encoding="utf-8")
        ctx = SimpleNamespace(
            pc=SimpleNamespace(
                STOPFILE=self.root / "STOP",
                DRY=False,
                FLOW=pc.FLOW,
                state_path=lambda _number: self.state_file,
            ),
            external_entry="run",
            external_context={"requested_pr": PR},
            shared=SimpleNamespace(),
        )
        selected = {"kind": "pr", "number": PR, "requested": True}

        def route(context, _kind, _number):
            context.shared.pr_snapshot = self.snapshot
            return "ready"

        with (
            patch.object(shared_steps, "_register_environment"),
            patch.object(shared_steps, "_choose", return_value=selected),
            patch.object(shared_steps, "_route_candidate", side_effect=route),
        ):
            outcome = shared_steps.shared_select(ctx, {})

        self.assertEqual(outcome, "build_disabled")
        self.assertIn("saved status is free", ctx.why)


if __name__ == "__main__":
    unittest.main()
