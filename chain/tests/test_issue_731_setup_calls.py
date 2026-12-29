"""Setup that only looks around writes nothing on a fresh host, and still counts where the account's calls are counted (#731)."""

import contextlib
import hashlib
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import github

TOKEN = "fixture-token"


class SetupCalls(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="setup-calls-")
        self.addCleanup(folder.cleanup)
        self.state = pathlib.Path(folder.name) / "state"
        for patch in (mock.patch.dict(os.environ, {"PR_CHAIN_STATE_DIR": str(self.state)}),
                      mock.patch.dict(github._LOGIN_MEMO, clear=True)):
            patch.start()
            self.addCleanup(patch.stop)
        self.sent = []
        self.addCleanup(github.set_spawn, None)
        github.set_spawn(self.spawn)

    def spawn(self, argv, **_):
        self.sent.append(argv[1:])
        return subprocess.CompletedProcess(argv, 0, "main\n", "")

    def look(self):
        return github.run(["api", "repos/o/r", "--jq", ".default_branch"], env={**os.environ, "GH_TOKEN": TOKEN},
                          rate_guard=False)

    def test_a_host_without_records_stays_untouched(self):
        self.assertEqual(self.look().stdout, "main\n")
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.state.exists())

    def test_a_host_that_counts_this_account_counts_the_call_too(self):
        self.state.mkdir(mode=0o700)
        key = hashlib.sha256(TOKEN.encode()).hexdigest()[:16]
        (self.state / "logins.json").write_text(json.dumps({key: "someone"}))
        self.assertEqual(self.look().stdout, "main\n")
        self.assertEqual(len(self.sent), 1)
        with contextlib.closing(sqlite3.connect(self.state / "gh-limit" / "someone.line.db")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM calls").fetchone(), (1,))


if __name__ == "__main__":
    unittest.main()
