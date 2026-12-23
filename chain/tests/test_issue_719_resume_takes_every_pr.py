"""#719: a resume pass started the way the loop starts it takes every parked PR, not only the lowest number."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue719_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class ResumeEveryParkedPR(unittest.TestCase):
    def command(self, *args):
        """Run the real command line with three parked PRs; return the numbers whose chain started."""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for number in (12, 13, 14):
                path = work / "prs" / str(number) / "STATE.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({"status": "WAITING-CI"}))
            started = []

            def run_chain(_globals, number, _args, **_kwargs):
                started.append(number)
                return "IDLE"

            shared = pc.chain_engine.shared_steps
            with (
                patch.object(sys, "argv", ["pr-chain", *args]),
                patch.object(pc, "WORK", work),
                patch.object(pc, "STOPFILE", work / "STOP"),
                patch.object(pc, "DRY", False),
                patch.object(pc.CFG, "land_mode", "pr"),
                patch.object(pc, "backup_config"),
                patch.object(pc, "with_lock", side_effect=lambda go, key: go()),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "pr_info", return_value={"state": "OPEN"}),
                patch.object(pc, "resume_worker_limit", return_value=2),
                patch.object(pc, "acquire_resume_worker_slot", side_effect=lambda _limit: types.SimpleNamespace(close=lambda: None)),
                patch.object(shared, "init"),
                patch.object(shared, "remote_resume_candidates", return_value=[]),
                patch.object(pc.chain_engine, "run", side_effect=run_chain),
                patch("builtins.print"),
            ):
                pc.main()
            return sorted(started)

    def test_the_loops_own_command_resumes_every_parked_pr(self):
        loop = (ROOT / "bin/pr-chain-loop").read_text()
        started_with = re.findall(r'spawn_logged_current\(log, "resume"((?:, "[^"]*")*)', loop)
        self.assertEqual(len(started_with), 1, "the loop starts resume in one place")
        extra = re.findall(r'"([^"]*)"', started_with[0])
        self.assertEqual(self.command("resume", *extra), [12, 13, 14])

    def test_a_count_still_limits_the_pass(self):
        self.assertEqual(self.command("resume", "--count", "1"), [12])
        self.assertEqual(self.command("resume", "--count", "2"), [12, 13])

    def test_auto_still_takes_one_by_default(self):
        with (
            patch.object(sys, "argv", ["pr-chain", "auto"]),
            patch.object(pc, "backup_config"),
            patch.object(pc, "with_lock", side_effect=lambda go, key: go()),
            patch.object(pc, "_run_workflow", return_value="BATCH-READY") as run,
            patch("builtins.print"),
        ):
            pc.main()
        self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
