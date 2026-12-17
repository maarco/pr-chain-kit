"""Issue #361: with no [ui] stack_script a UI stack can never come up, so the picker holds a PR that ended STACK-DOWN at its
head instead of retrying it. A repo with a stack script keeps the retries. No gh and no git: both are stubbed."""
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
loader = importlib.machinery.SourceFileLoader("issue361_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class StackDownWithoutStack(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def reason(self, stack_script, status="STACK-DOWN", head="h1", tried=1):
        pr = {"number": 361, "author": {"login": "owner"}, "headRefOid": head, "headRefName": "feature", "labels": []}
        no_git = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch.object(pc, "WORK", self.work), patch.object(pc, "CLAIMS", self.work / "claims"), \
                patch.object(pc, "BATCH", self.work / "batch.json"), patch.object(pc, "UI_STACK", stack_script), \
                patch.object(pc.CFG, "lane_root", self.work), patch.object(pc.CFG, "lane_status_dir", None), \
                patch.object(pc, "OUR_AUTHORS", {"owner"}), patch.object(pc, "exclusion", return_value=None), \
                patch.object(pc, "sh", return_value=no_git), patch.object(pc, "gh_cached", side_effect=RuntimeError):
            path = pc.state_path(361)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"status": status, "head": "h1", "why": "stack", "retries": {"h1": tried}}))
            return pc.owner_reason(pr, "")

    def test_no_stack_script_holds_the_head(self):
        self.assertIn("ended STACK-DOWN at this head", self.reason(None) or "")

    def test_no_stack_script_frees_a_new_head(self):
        self.assertIsNone(self.reason(None, head="h2"))

    def test_no_stack_script_keeps_other_retries(self):
        self.assertIsNone(self.reason(None, status="ERROR"))

    def test_stack_script_keeps_the_retries(self):
        script = self.work / "ui_stack.py"
        self.assertIsNone(self.reason(script))
        self.assertIn("needs a person", self.reason(script, tried=pc.RETRY_CAP))


if __name__ == "__main__":
    unittest.main()
