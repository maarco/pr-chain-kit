"""Missing PR state updates and stray folders must not break status."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
loader = importlib.machinery.SourceFileLoader("issue348_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class MissingPr(unittest.TestCase):
    def test_missing_pr_error_and_stray_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            with patch.object(pc, "WORK", work), patch.object(pc, "LEDGER", work / "ledger.jsonl"), \
                    patch.object(pc, "log") as log:
                pc.die(None, "ERROR", "gh rate limit")
                pc.set_state(None, status="ERROR", why="gh failed")
                self.assertFalse((work / "prs" / "None").exists())
                rows = [json.loads(line) for line in pc.LEDGER.read_text().splitlines()]
                self.assertEqual([(r["pr"], r["stage"], r["why"]) for r in rows],
                                 [(None, "end", "gh rate limit"), (None, "end", "gh failed")])
                self.assertEqual(log.call_count, 2)
                pc.set_state(10, status="ERROR", why="valid")
                pc.set_state(2, status="READY")
                for name in ("None", "junk", "²"):
                    folder = work / "prs" / name
                    folder.mkdir(parents=True)
                    (folder / "STATE.json").write_text('{"status":"ERROR"}')
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    pc.cmd_status(None)
                self.assertEqual([p.parent.name for p in pc.pr_state_files()], ["2", "10"])
                self.assertIn("#   2", output.getvalue())
                self.assertIn("#  10", output.getvalue())
                self.assertNotIn("junk", output.getvalue())


if __name__ == "__main__":
    unittest.main()
