"""#741: an independent batch turn respects PR landing mode."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()


def load_chain():
    loader = importlib.machinery.SourceFileLoader("prchain_741_mode", str(ROOT / "bin/pr-chain"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_741_mode", loader))
    loader.exec_module(module)
    return module


pc = load_chain()


class BatchStepMode(unittest.TestCase):
    def test_pr_mode_does_not_plan_a_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            head = "a" * 40
            state = {17: {"status": "BATCH-READY", "gate_head": head}}
            planned = []

            def shared_step(args, run_chains=True):
                return pc._batch_step_body(args, run_chains=run_chains)

            with (
                patch.object(pc.CFG, "land_mode", "pr"),
                patch.object(pc, "BATCH", Path(tmp) / "batch.json"),
                patch.object(pc, "DRY", False),
                patch.object(pc, "SHARED_BATCH_VERIFIED", None),
                patch.object(pc, "batch_ready", return_value=state),
                patch.object(pc, "pr_info", return_value={"state": "OPEN", "headRefName": "pr-17"}),
                patch.object(pc, "branch_head", return_value=head),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "batch_plan", side_effect=lambda *_args: planned.append(17)),
                patch.object(pc, "_shared_batch_step", side_effect=shared_step),
                patch.object(pc, "with_lock", side_effect=lambda fn, **_kwargs: fn()),
                patch.object(pc, "_shared_batch_finish_claims"),
            ):
                pc.batch_step(types.SimpleNamespace(), run_chains=False)

            self.assertEqual(planned, [], "PR mode must not plan a batch from a BATCH-READY state")


if __name__ == "__main__":
    unittest.main()
