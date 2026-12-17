"""Resume approved PRs whose conflicting base prevents required CI from starting."""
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
loader = importlib.machinery.SourceFileLoader("issue340_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
__import__("gh_legacy").legacy(pc)  # its gh_json stubs answer the GitHub client too (#353)


class WaitingCiConflict(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.state = {"status": "WAITING-CI", "head": "h1", "gate_head": "h1", "ci_wait": ""}
        with patch.object(pc, "WORK", self.work):
            path = pc.state_path(1)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(self.state))

    def resume(self, merge_status):
        info = {"state": "OPEN", "author": {"login": "owner"}, "headRefOid": "h1",
                "mergeStateStatus": merge_status}
        rollup = {"headRefOid": "h1", "statusCheckRollup": [
            {"name": "dod/ready-for-review", "status": "COMPLETED", "conclusion": "SUCCESS"}]}
        args = types.SimpleNamespace()
        with patch.object(pc, "WORK", self.work), patch.object(pc, "STOPFILE", self.work / "STOP"), \
                patch.object(pc, "OUR_AUTHORS", {"owner"}), patch.object(pc, "pr_info", return_value=info), \
                patch.object(pc, "branch_head", return_value="h1"), patch.object(pc, "log"), \
                patch.object(pc, "gh_json", return_value=rollup), \
                patch.object(pc.kit, "CHECKS", ["required-ci"]), patch.object(pc, "run_chain") as run:
            self.assertTrue(pc.ci_pending(1, "h1"))
            pc.resume_all(args)
            return run.call_args_list, args

    def test_conflicting_approved_pr_resumes_landing(self):
        calls, args = self.resume("DIRTY")
        self.assertEqual(calls, [unittest.mock.call(1, args, approved=self.state)])

    def test_blocked_pr_with_pending_checks_keeps_waiting(self):
        calls, _ = self.resume("BLOCKED")
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
