"""#626: resume honors the requested number of PRs."""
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
loader = importlib.machinery.SourceFileLoader("issue626_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class ResumeCountTests(unittest.TestCase):
    def run_resume(self, count, land_mode="pr"):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for number in (12, 13):
                path = work / "prs" / str(number) / "STATE.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({"status": "WAITING-CI"}))
            resumed = []

            def run_chain(_globals, number, _args, **_kwargs):
                resumed.append(number)
                return "MOCK"

            shared = pc.chain_engine.shared_steps
            with (
                patch.object(pc, "WORK", work),
                patch.object(pc, "STOPFILE", work / "STOP"),
                patch.object(pc, "DRY", False),
                patch.object(pc.CFG, "land_mode", land_mode),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "pr_info", return_value={"state": "OPEN"}),
                patch.object(pc, "resume_worker_limit", return_value=2),
                patch.object(pc, "acquire_resume_worker_slot", side_effect=lambda _limit: types.SimpleNamespace(close=lambda: None)),
                patch.object(shared, "init"),
                patch.object(shared, "remote_resume_candidates", return_value=[]),
                patch.object(pc.chain_engine, "run", side_effect=run_chain),
                patch.object(pc, "batch_step", return_value=[]) as batch_step,
            ):
                result = pc.resume_all(types.SimpleNamespace(count=count, land=False))
            return result, resumed, batch_step.call_count

    def test_count_one_resumes_at_most_one_pr(self):
        result, resumed, batch_calls = self.run_resume(1)
        self.assertEqual(result, [(12, "MOCK")])
        self.assertEqual(resumed, [12])
        self.assertEqual(batch_calls, 0)

    def test_count_zero_does_not_resume_prs(self):
        result, resumed, batch_calls = self.run_resume(0)
        self.assertEqual(result, [])
        self.assertEqual(resumed, [])
        self.assertEqual(batch_calls, 0)

    def test_count_zero_does_not_start_batch_landing(self):
        result, resumed, batch_calls = self.run_resume(0, land_mode="batch")
        self.assertEqual(result, [])
        self.assertEqual(resumed, [])
        self.assertEqual(batch_calls, 0)


if __name__ == "__main__":
    unittest.main()
