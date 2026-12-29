"""#742: the first account lookup must wait in a GitHub line and be counted there."""
import importlib
import os
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
github = importlib.import_module("github")


class IdentityLine(unittest.TestCase):
    def test_first_account_lookup_is_counted_with_the_call_it_unblocks(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix="gh742-identity-"))
        token = "ghp_review_identity_line"
        env = dict(os.environ, GH_TOKEN=token, PR_CHAIN_STATE_DIR=str(root))
        sent = []

        def spawn(argv, **_kwargs):
            sent.append(argv[1:])
            text = "chainbot" if argv[1:3] == ["api", "user"] else "{}"
            return subprocess.CompletedProcess(argv, 0, text, "")

        os.environ.update(HOME=str(root), GH_TOKEN=token, PR_CHAIN_STATE_DIR=str(root))
        github._LOGIN_MEMO.clear()
        github.set_spawn(spawn)
        try:
            result = github.run(["pr", "view", "1"], env=env)
            self.assertEqual(result.returncode, 0)
            rows = []
            for path in (root / "gh-limit").glob("*.line.db"):
                with sqlite3.connect(path) as db:
                    rows.append(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0])
            self.assertEqual(sum(rows), len(sent), f"line calls {sum(rows)} != gh starts {len(sent)}: {sent}")
            self.assertEqual(sent[0][:3], ["api", "user", "--jq"])
            self.assertEqual(sent[1][:2], ["pr", "view"])
        finally:
            github.set_spawn(None)


if __name__ == "__main__":
    unittest.main()
