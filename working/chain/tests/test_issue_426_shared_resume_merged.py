"""#426: shared resume ends a merged or closed PR instead of retrying its parked local state forever."""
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
loader = importlib.machinery.SourceFileLoader("issue426_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class SharedResumeMerged(unittest.TestCase):
    def test_merged_and_closed_prs_end_and_open_ones_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for number in (412, 413, 419):
                path = work / "prs" / str(number) / "STATE.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({"status": "WAITING-CI", "head": "h1"}))
            states = {412: "MERGED", 413: "CLOSED", 419: "OPEN"}
            resumed, cleaned = [], []
            shared = pc.chain_engine.shared_steps
            # Shared mode with no owner: the label-removal write in die() is refused, as on a real resume pass.
            with patch.object(pc, "WORK", work), patch.object(pc, "STOPFILE", work / "STOP"), \
                    patch.object(pc.CFG, "land_mode", "pr"), patch.object(pc, "DRY", False), \
                    patch.object(pc.config, "SHARED_CONFIG", {}), patch.object(pc, "SHARED_OWNER", None), \
                    patch.object(pc, "SHARED_BATCH_PUBLISHER", None), \
                    patch.object(pc, "pr_info", side_effect=lambda n, **_kw: {"state": states[n]}), \
                    patch.object(pc, "chain_label"), patch.object(pc, "ledger"), patch.object(pc, "log"), \
                    patch.object(pc, "cleanup_pr", side_effect=lambda n, **_kw: cleaned.append(n)), \
                    patch.object(shared, "init"), patch.object(shared, "remote_resume_candidates", return_value=[]), \
                    patch.object(pc.chain_engine, "run",
                                 side_effect=lambda _g, n, *_a, **_kw: resumed.append(n) or "IDLE"):
                results = pc.shared_resume_all(types.SimpleNamespace())
            self.assertEqual(resumed, [419])
            self.assertEqual(cleaned, [412, 413])
            self.assertEqual(sorted(results), [(412, "MERGED"), (413, "CLOSED"), (419, "IDLE")])
            for number, status in ((412, "MERGED"), (413, "CLOSED"), (419, "WAITING-CI")):
                self.assertEqual(json.loads((work / "prs" / str(number) / "STATE.json").read_text())["status"], status)


if __name__ == "__main__":
    unittest.main()
