"""Issue #359: a PR that ended POLICY-HOLD stays parked at its head. The picker reads a cached PR list, which can be older
than the needs-person label, so a missing label there is no proof a person removed it. No gh and no git: both are stubbed."""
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
loader = importlib.machinery.SourceFileLoader("issue359_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class PolicyHoldAtSameHead(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def reason(self, head="h1", listed=False, live=True):
        """listed: the cached list shows the label. live: GitHub shows it now (None: the read fails)."""
        label = [{"name": pc.NEEDS_PERSON_LABEL}]
        pr = {"number": 359, "author": {"login": "owner"}, "headRefOid": head, "headRefName": "feature",
              "labels": label if listed else []}

        def sh(*cmd, **kw):
            if cmd[:3] == ("gh", "pr", "view"):
                if live is None:
                    return types.SimpleNamespace(returncode=1, stdout="", stderr="HTTP 502")
                return types.SimpleNamespace(returncode=0, stdout=json.dumps({"labels": label if live else []}), stderr="")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch.object(pc, "WORK", self.work), patch.object(pc, "CLAIMS", self.work / "claims"), \
                patch.object(pc, "BATCH", self.work / "batch.json"), \
                patch.object(pc.CFG, "lane_root", self.work), patch.object(pc.CFG, "lane_status_dir", None), \
                patch.object(pc, "OUR_AUTHORS", {"owner"}), patch.object(pc, "exclusion", return_value=None), \
                patch.object(pc, "sh", sh), patch.object(pc, "gh_cached", side_effect=RuntimeError):
            path = pc.state_path(359)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"status": "POLICY-HOLD", "head": "h1", "why": "history rewrite",
                                        "chain_label": pc.NEEDS_PERSON_LABEL}))
            return pc.owner_reason(pr, "")

    def test_list_older_than_the_label_keeps_the_hold(self):
        self.assertIn("needs a person", self.reason() or "")

    def test_listed_label_keeps_the_hold(self):
        self.assertIn("needs a person", self.reason(listed=True) or "")

    def test_failed_label_read_keeps_the_hold(self):
        self.assertIn("needs a person", self.reason(live=None) or "")

    def test_new_head_is_picked(self):
        self.assertIsNone(self.reason(head="h2"))

    def test_label_removed_by_a_person_is_picked(self):
        self.assertIsNone(self.reason(live=False))


if __name__ == "__main__":
    unittest.main()
