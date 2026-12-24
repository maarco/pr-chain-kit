"""Resume respects operator exclusions before acting on waiting PRs."""
import fixture_config  # noqa: E402,I001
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
loader = importlib.machinery.SourceFileLoader("issue390_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class ResumeExcluded(unittest.TestCase):
    def test_excluded_waiting_prs_are_untouched(self):
        for status in ("AWAIT-HUMAN", "WAITING-CI", "LAND-STOPPED", "READY", "BATCH-READY"):
            for entry in ("7 held by operator", "branch:feature/ held by operator"):
                with self.subTest(status=status, entry=entry), tempfile.TemporaryDirectory() as tmp:
                    work = Path(tmp)
                    state = {"status": status, "head": "h1", "gate_head": "h1", "why": "nothing failing"}
                    path = work / "prs" / "7" / "STATE.json"
                    path.parent.mkdir(parents=True)
                    path.write_text(json.dumps(state))
                    exclude = work / "exclude.txt"
                    exclude.write_text(entry + "\n")
                    info = {"state": "OPEN", "author": {"login": "owner"}, "headRefName": "feature/test",
                            "headRefOid": "h1"}
                    with patch.object(pc, "WORK", work), patch.object(pc, "EXCLUDE", exclude), \
                            patch.object(pc, "STOPFILE", work / "STOP"), patch.object(pc.CFG, "land_mode", "pr"), \
                            patch.object(pc, "OUR_AUTHORS", {"owner"}), patch.object(pc, "pr_info", return_value=info), \
                            patch.object(pc, "human_signal", return_value=("approved", None)), \
                            patch.object(pc, "ci_pending", return_value=False), patch.object(pc, "pr_updated", return_value=0), \
                            patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=[]), \
                            patch.object(pc, "branch_head", return_value="h1"), patch.object(pc.chain_engine, "run") as run, \
                            patch.object(pc, "log") as log:
                        self.assertEqual(pc.resume_all(types.SimpleNamespace()), [])
                        run.assert_not_called()
                        self.assertEqual(json.loads(path.read_text()), state)
                        self.assertEqual(log.call_count, 1)
                        self.assertIn("excluded", log.call_args.args[0])

    def test_numbered_exclusion_does_not_fetch_or_change_closed_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            path = work / "prs" / "7" / "STATE.json"
            path.parent.mkdir(parents=True)
            path.write_text('{"status": "AWAIT-HUMAN"}')
            exclude = work / "exclude.txt"
            exclude.write_text("7 held\n")
            with patch.object(pc, "WORK", work), patch.object(pc, "EXCLUDE", exclude), \
                    patch.object(pc, "STOPFILE", work / "STOP"), patch.object(pc.CFG, "land_mode", "pr"), \
                    patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=[]), \
                    patch.object(pc, "pr_info", side_effect=RuntimeError("unavailable")) as info, \
                    patch.object(pc, "log") as log:
                self.assertEqual(pc.resume_all(types.SimpleNamespace()), [])
                info.assert_not_called()
                self.assertEqual(json.loads(path.read_text()), {"status": "AWAIT-HUMAN"})
                self.assertEqual(log.call_count, 1)
                self.assertIn("excluded", log.call_args.args[0])

    def test_unreadable_exclusion_file_skips_waiting_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            state = {"status": "AWAIT-HUMAN", "head": "h1", "gate_head": "h1"}
            path = work / "prs" / "7" / "STATE.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(state))
            exclude = work / "exclude.txt"
            exclude.write_text("7 held\n")
            exclude.chmod(0)
            with patch.object(pc, "WORK", work), patch.object(pc, "EXCLUDE", exclude), \
                    patch.object(pc, "STOPFILE", work / "STOP"), patch.object(pc.CFG, "land_mode", "pr"), \
                    patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=[]), \
                    patch.object(pc, "pr_info") as info, patch.object(pc, "log") as log:
                self.assertEqual(pc.resume_all(types.SimpleNamespace()), [])
                info.assert_not_called()
                self.assertEqual(json.loads(path.read_text()), state)
                self.assertEqual(log.call_count, 1)
                self.assertIn("exclude.txt", log.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
