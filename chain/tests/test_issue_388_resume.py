"""A batch fixer must not prevent subsequent resume passes."""
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
loader = importlib.machinery.SourceFileLoader("issue388_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class ResumeConcurrency(unittest.TestCase):
    def test_batch_fixer_does_not_block_next_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            stop = threading.Event()
            entered = threading.Event()
            finished = threading.Event()
            batch = work / "batch.json"
            seed = work / "seed.md"
            seed.write_text("FAIL\n")
            batch.write_text(json.dumps({"fix": [{"pr": 1, "head": "h1", "seed": str(seed)}]}))
            state = work / "prs" / "1" / "STATE.json"
            state.parent.mkdir(parents=True)
            state.write_text(json.dumps({"status": "BATCH-READY", "head": "h1", "gate_head": "h1"}))
            info = {"state": "OPEN", "headRefOid": "h1", "author": {"login": "owner"}}

            def fixer(*args, **kwargs):
                entered.set()
                stop.wait(5)
                return "DONE"

            def resume():
                try:
                    pc.resume_all(types.SimpleNamespace())
                finally:
                    finished.set()

            with patch.object(pc, "WORK", work), patch.object(pc, "BATCH", batch), \
                    patch.object(pc, "STOPFILE", work / "STOP"), patch.object(pc.CFG, "land_mode", "batch"), \
                    patch.object(pc, "pr_info", return_value=info), patch.object(pc, "branch_head", return_value="h1"), patch.object(pc, "is_our_author", return_value=True), \
                    patch.object(pc, "exclusion", return_value=None), patch.object(pc, "held_label", return_value=False), \
                    patch.object(pc, "approval_withdrawn", return_value=None), patch.object(pc, "batch_plan"), \
                    patch.object(pc, "run_chain", side_effect=fixer), patch.object(pc, "log"):
                thread = threading.Thread(target=resume, daemon=True)
                thread.start()
                try:
                    self.assertTrue(entered.wait(2), "batch fixer did not start")
                    self.assertTrue(finished.wait(0.2), "resume remains blocked by the batch fixer")
                finally:
                    stop.set()
                    thread.join(2)


if __name__ == "__main__":
    unittest.main()
