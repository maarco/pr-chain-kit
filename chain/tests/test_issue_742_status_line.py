"""#742: `pr-chain status` names who called GitHub most in the last hour, and the longest wait."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue742_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class StatusLine(unittest.TestCase):
    def test_status_prints_the_busiest_callers_and_the_longest_wait(self):
        state = Path(tempfile.mkdtemp(prefix="gh742-status-"))
        folder = state / "gh-limit"
        folder.mkdir()
        (folder / "chainbot.core.json").write_text(json.dumps({"limit": 5000, "remaining": 4000}))
        line, now = pc.gh_line.Line("chainbot", folder), time.time()
        self.addCleanup(line.close)
        line.open().executemany(
            "INSERT INTO calls(pid,resource,caller,points,quota,wrote,content,started,until,ended,waited) "
            "VALUES(0,'core',?,1,0,0,?,?,?,?,?)",
            [("pr-chain run api", 1, now - 30, now - 29, now - 29, 2.0),
             ("pr-chain run api", 0, now - 20, now - 19, now - 19, 41.0),
             ("land_pr.py land api", 0, now - 10, now - 9, now - 9, 0.0)])
        with patch.dict(os.environ, {"PR_CHAIN_STATE_DIR": str(state)}):
            rows = [row for row in pc.github_lines() if row.startswith("GitHub chainbot line:")]
        self.assertEqual("|".join(rows), "GitHub chainbot line: 0 running, 0 waiting; last hour 3 calls, 1 of them create "
                         "content, longest wait 41 s; most: pr-chain run api 2, land_pr.py land api 1")


if __name__ == "__main__":
    unittest.main()
