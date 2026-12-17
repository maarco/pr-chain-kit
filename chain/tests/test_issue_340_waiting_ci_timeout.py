"""Resume approved PRs when required CI never starts before the wait limit."""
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
loader = importlib.machinery.SourceFileLoader("issue340_timeout_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
__import__("gh_legacy").legacy(pc)  # its gh_json stubs answer the GitHub client too (#353)
fixture_config.start_at_pr_steps()  # no GitHub here: runs begin at the per-PR steps this test covers


class WaitingCiTimeout(unittest.TestCase):
    def test_missing_required_check_after_wait_limit_restarts_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            state = {"status": "WAITING-CI", "head": "h1", "gate_head": "h1", "ci_wait": "",
                     "ci_wait_at": {"h1": 1}}
            path = work / "prs" / "1" / "STATE.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(state))
            info = {"state": "OPEN", "author": {"login": "owner"}, "headRefOid": "h1",
                    "mergeStateStatus": "CLEAN"}
            rollup = {"headRefOid": "h1", "statusCheckRollup": [{"name": "dod/ready-for-review",
                       "status": "COMPLETED", "conclusion": "SUCCESS"}]}
            args = types.SimpleNamespace()
            # no GitHub here: the remote candidate scan is stubbed to offer PR 1, the parked PR this test sets up
            with patch.object(pc, "WORK", work), patch.object(pc, "STOPFILE", work / "STOP"), \
                    patch.object(pc, "OUR_AUTHORS", {"owner"}), patch.object(pc, "pr_info", return_value=info), \
                    patch.object(pc, "branch_head", return_value="h1"), patch.object(pc, "gh_json", return_value=rollup), \
                    patch.object(pc.kit, "CHECKS", ["required-ci"]), patch.object(pc, "LIM", dict(pc.LIM, ci_wait_max_minutes=1)), \
                    patch.object(pc.time, "time", return_value=120), \
                    patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=[(1, state)]), \
                    patch.object(pc, "run_chain") as run:
                pc.resume_all(args)
            run.assert_called_once_with(1, args, approved=state)


if __name__ == "__main__":
    unittest.main()
