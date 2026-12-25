"""#741: a batch turn leaves a fixer for the normal resume pass."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()


def load_chain():
    loader = importlib.machinery.SourceFileLoader("prchain_741_resume", str(ROOT / "bin/pr-chain"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_741_resume", loader))
    loader.exec_module(module)
    return module


pc = load_chain()


class BatchResume(unittest.TestCase):
    def test_normal_resume_runs_a_queued_batch_fixer(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            number = 17
            state = {"status": "BATCH-READY", "head": "a" * 40, "gate_head": "a" * 40}
            state_path = work / "prs" / str(number) / "STATE.json"
            state_path.parent.mkdir(parents=True)
            state_path.write_text(json.dumps(state))
            seed = state_path.parent / "batch-red.md"
            seed.write_text("FAIL\n")
            batch_path = work / "batch.json"
            batch_path.write_text(json.dumps({"pr": None, "queue": [], "held": [], "fix": [
                {"pr": number, "head": "a" * 40, "seed": str(seed)},
            ]}))
            ran = []

            def run_chain(pr, _args, **kwargs):
                ran.append((pr, kwargs.get("seed")))
                return "BATCH-READY"

            with (
                patch.object(pc, "WORK", work), patch.object(pc, "BATCH", batch_path),
                patch.object(pc, "STOPFILE", work / "STOP"), patch.object(pc, "DRY", False),
                patch.object(pc.CFG, "land_mode", "batch"), patch.object(pc, "pr_state_files", return_value=[]),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "pr_info", return_value={
                    "state": "OPEN", "headRefName": "pr-17", "headRefOid": "a" * 40,
                    "isCrossRepository": True,
                }),
                patch.object(pc.chain_engine.shared_steps, "init"),
                patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=[]),
                patch.object(pc, "resume_worker_limit", return_value=1),
                patch.object(pc, "acquire_resume_worker_slot", return_value=types.SimpleNamespace(close=lambda: None)),
                patch.object(pc, "batch_step", return_value=[]), patch.object(pc, "run_chain", side_effect=run_chain),
                patch.object(pc, "with_lock", side_effect=lambda fn, **_kwargs: fn()), patch("builtins.print"),
            ):
                result = pc.shared_resume_all(types.SimpleNamespace(count=None))

            self.assertEqual(result, [(number, "BATCH-READY")])
            self.assertEqual(ran, [(number, seed)])
            self.assertFalse(json.loads(batch_path.read_text()).get("fix"))

    def test_normal_resume_drops_a_seed_when_the_member_head_moved(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            number = 18
            state = {"status": "BATCH-READY", "head": "a" * 40, "gate_head": "a" * 40}
            state_path = work / "prs" / str(number) / "STATE.json"
            state_path.parent.mkdir(parents=True)
            state_path.write_text(json.dumps(state))
            seed = state_path.parent / "batch-red.md"
            seed.write_text("FAIL\n")
            batch_path = work / "batch.json"
            batch_path.write_text(json.dumps({"pr": None, "queue": [], "held": [], "fix": [
                {"pr": number, "head": "a" * 40, "seed": str(seed)},
            ]}))
            ran = []

            def run_chain(pr, _args, **kwargs):
                ran.append((pr, kwargs.get("seed")))
                return "BATCH-READY"

            with (
                patch.object(pc, "WORK", work), patch.object(pc, "BATCH", batch_path),
                patch.object(pc, "STOPFILE", work / "STOP"), patch.object(pc, "DRY", False),
                patch.object(pc.CFG, "land_mode", "batch"), patch.object(pc, "pr_state_files", return_value=[]),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "pr_info", return_value={
                    "state": "OPEN", "headRefName": "pr-18", "headRefOid": "b" * 40,
                    "isCrossRepository": True,
                }),
                patch.object(pc.chain_engine.shared_steps, "init"),
                patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=[]),
                patch.object(pc, "resume_worker_limit", return_value=1),
                patch.object(pc, "acquire_resume_worker_slot", return_value=types.SimpleNamespace(close=lambda: None)),
                patch.object(pc, "batch_step", return_value=[]), patch.object(pc, "run_chain", side_effect=run_chain),
                patch.object(pc, "with_lock", side_effect=lambda fn, **_kwargs: fn()), patch("builtins.print"),
            ):
                result = pc.shared_resume_all(types.SimpleNamespace(count=None))

            self.assertEqual(result, [(number, "BATCH-READY")])
            self.assertEqual(ran, [(number, None)])

    def test_successful_fixer_is_not_repeated_if_batch_lock_was_busy(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            number = 19
            head = "c" * 40
            state_path = work / "prs" / str(number) / "STATE.json"
            state_path.parent.mkdir(parents=True)
            state_path.write_text(json.dumps({"status": "BATCH-READY", "head": head, "gate_head": head}))
            seed = state_path.parent / "batch-red.md"
            seed.write_text("FAIL\n")
            batch_path = work / "batch.json"
            record = {"pr": number, "head": head, "seed": str(seed)}
            batch_path.write_text(json.dumps({"pr": None, "queue": [], "held": [], "fix": [record]}))
            ran, lock_held = [], [True]

            def batch_lock(fn, **_kwargs):
                return [] if lock_held[0] else fn()

            def run_chain(pr, _args, **kwargs):
                ran.append((pr, kwargs.get("seed")))
                return "BATCH-READY"

            with (
                patch.object(pc, "WORK", work), patch.object(pc, "BATCH", batch_path),
                patch.object(pc, "STOPFILE", work / "STOP"), patch.object(pc, "DRY", False),
                patch.object(pc.CFG, "land_mode", "batch"), patch.object(pc, "pr_state_files", return_value=[]),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "pr_info", return_value={
                    "state": "OPEN", "headRefName": "pr-19", "headRefOid": head, "isCrossRepository": True,
                }),
                patch.object(pc.chain_engine.shared_steps, "init"),
                patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=[]),
                patch.object(pc, "resume_worker_limit", return_value=1),
                patch.object(pc, "acquire_resume_worker_slot", return_value=types.SimpleNamespace(close=lambda: None)),
                patch.object(pc, "batch_step", return_value=[]), patch.object(pc, "run_chain", side_effect=run_chain),
                patch.object(pc, "with_lock", side_effect=batch_lock), patch("builtins.print"),
            ):
                pc.shared_resume_all(types.SimpleNamespace(count=None))
                lock_held[0] = False
                pc.shared_resume_all(types.SimpleNamespace(count=None))

            self.assertEqual(ran, [(number, seed)])


if __name__ == "__main__":
    unittest.main()
