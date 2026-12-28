"""#633 with #748: a cleared stage does not wake a claim that disagrees with the saved PR status."""

import fixture_config
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue633_mismatch_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
shared_steps = pc.chain_engine.shared_steps
from shared_authority import ClaimLifecycle, ResourceIdentity, ResourceKind  # noqa: E402

PR = 101
KEY = "0123456789abcdef"


class MismatchedClaimTest(unittest.TestCase):
    def wake(self, condition):
        """This host saved a machine failure at a stage that works again; the claim waits for `condition`."""
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "STATE.json"
            state.write_text(json.dumps({"status": "STACK-DOWN", "head": "a" * 40, "stage_failure_key": KEY}))
            snapshot = SimpleNamespace(record=SimpleNamespace(
                resource=ResourceIdentity(pc.REPO, ResourceKind.PR, PR), lifecycle=ClaimLifecycle.WAITING,
                generation="g", wake_condition=condition, pending_effect=None))
            ctx = SimpleNamespace(
                pc=SimpleNamespace(
                    FLOW=pc.FLOW, state_path=lambda _number: state,
                    stage_failure_resume_decision=lambda *_: {"allowed": True, "cleared": True, "probe": False}),
                external_entry="resume", external_context={}, shared=SimpleNamespace(), why="")
            with patch.object(shared_steps, "_read_remote_checkpoint", return_value=None):
                result = shared_steps._wake_satisfied(ctx, {"kind": "pr", "number": PR, "requested": False}, snapshot)
            return result, ctx.why

    def test_a_claim_parked_with_another_status_stays_parked(self):
        result, why = self.wake("status:LAND-STOPPED")
        self.assertEqual(result, (True, False))
        self.assertIn("claim waits for status:LAND-STOPPED but saved status is STACK-DOWN", why)

    def test_a_matching_claim_resumes_once_the_stage_works(self):
        self.assertEqual(self.wake("status:STACK-DOWN")[0], (True, True))


if __name__ == "__main__":
    unittest.main()
