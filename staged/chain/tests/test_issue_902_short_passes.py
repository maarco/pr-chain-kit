"""#902: a resume pass leaves whole new reviews to the free threads and lands what is finished before it retries the rest."""
import fixture_config  # noqa: I001

import importlib.machinery
import importlib.util
import json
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
loader = importlib.machinery.SourceFileLoader("short_passes", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

SEEN, NEW = "a" * 40, "b" * 40
SAVES = {
    11: {"status": "RECOVERY-RETRY", "head": SEEN},
    12: {"status": "AWAIT-HUMAN", "head": SEEN, "gate_head": SEEN},  # new commits came after the pictures
    13: {"status": "AWAIT-HUMAN", "head": SEEN, "gate_head": SEEN},
    14: {"status": "READY", "head": SEEN},
}


class ShortPasses(unittest.TestCase):
    def resume(self, *, threads, claims=()):
        """One pass over the four pull requests; returns those it ran itself, in order, and every outcome."""
        ran = []
        with tempfile.TemporaryDirectory() as folder:
            files = []
            for number, state in SAVES.items():
                files.append(Path(folder) / "prs" / str(number) / "STATE.json")
                files[-1].parent.mkdir(parents=True)
                files[-1].write_text(json.dumps(state))
            with (
                patch.object(pc, "WORK", Path(folder)), patch.object(pc, "STOPFILE", Path(folder) / "STOP"),
                patch.object(pc, "DRY", False), patch.object(pc, "pr_state_files", return_value=files),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "pr_info", side_effect=lambda number: {
                    "state": "OPEN", "headRefName": "b", "headRefOid": NEW if number == 12 else SEEN}),
                patch.object(pc.chain_engine.shared_steps, "init"),
                patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=list(claims)),
                patch.object(pc, "resume_worker_limit", return_value=threads),
                patch.object(pc, "acquire_resume_worker_slot", return_value=types.SimpleNamespace(close=lambda: None)),
                patch.object(pc, "_run_workflow", side_effect=lambda number, *_a, **_k: ran.append(number) or "DONE"),
                patch.object(pc, "upgrade_waits", return_value=False), patch("builtins.print"),
            ):
                results = pc.shared_resume_all(types.SimpleNamespace(count=None), workers=1)
        return ran, dict(results)

    def test_a_new_commit_after_the_pictures_is_left_to_a_free_thread(self):
        ran, results = self.resume(threads=3)
        self.assertNotIn(12, ran)
        self.assertEqual(results[12], "new commit: free for the next thread")

    def test_what_is_finished_lands_before_an_interrupted_run_is_retried(self):
        self.assertEqual(self.resume(threads=3)[0], [13, 14, 11])

    def test_with_one_thread_the_pass_runs_it_itself(self):
        self.assertEqual(self.resume(threads=1)[0], [12, 13, 14, 11])

    def test_a_newer_shared_state_decides(self):
        ran, _ = self.resume(threads=3, claims=[(12, {"status": "LAND-STOPPED", "head": NEW})])
        self.assertIn(12, ran)


if __name__ == "__main__":
    unittest.main()
