"""A stale picker list must not release a freshly parked PR."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue376_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class StalePark(unittest.TestCase):
    def test_park_release_requires_current_label_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pr = {"number": 376, "author": {"login": "owner"}, "headRefOid": "h1", "labels": []}
            ledger = []
            with patch.object(pc, "WORK", work), patch.object(pc, "CLAIMS", work / "claims"), \
                    patch.object(pc, "BATCH", work / "batch.json"), patch.object(pc.CFG, "lane_root", work), \
                    patch.object(pc.CFG, "lane_status_dir", None), patch.object(pc, "OUR_AUTHORS", {"owner"}), \
                    patch.object(pc, "exclusion", return_value=None), patch.object(pc, "ledger", side_effect=ledger.append), \
                    patch.object(pc, "gh_cached", side_effect=RuntimeError), \
                    patch.object(pc, "gh_json", return_value={"labels": [{"name": pc.NEEDS_PERSON_LABEL}]}) as read:
                pc.set_state(376, status="NEEDS-PERSON", head="h1", chain_label=pc.NEEDS_PERSON_LABEL)
                self.assertIn("needs a person", pc.owner_reason(pr, "") or "")
                self.assertEqual(ledger, [])
                read.assert_called_once()
                read.side_effect = RuntimeError("unavailable")
                self.assertIn("needs a person", pc.owner_reason(pr, "") or "")
                read.side_effect = None
                read.return_value = {"labels": []}
                self.assertIsNone(pc.owner_reason(pr, ""))
                self.assertEqual(ledger, [])


if __name__ == "__main__":
    unittest.main()
