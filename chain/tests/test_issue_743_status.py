"""#743: `pr-chain status` says how many requests GitHub counted that the line did not, from the counter in GitHub's own answers,
and names the program only where it is known."""
import contextlib
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

import fixture_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
HOME = pathlib.Path(tempfile.mkdtemp(prefix="gh743-home-"))
settings = json.loads((ROOT / "chain/tests/test-settings.json").read_text())
os.environ.update(HOME=str(HOME), PR_CHAIN_STATE_DIR=str(HOME / "state"), GH_TOKEN="ghp_" + "A" * 36, KIT_WORK=str(HOME / "work"),
                  PR_CHAIN_CONFIG=fixture_config.make(settings))
sys.path.insert(0, str(ROOT / "chain"))
import gh_line
import github

loader = importlib.machinery.SourceFileLoader("prchain_743", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_743", loader))
loader.exec_module(pc)


class Account:
    """GitHub's own counter for one account. A 304 is free."""

    def __init__(self):
        self.used, self.reset, self.status = 40, int(time.time()) + 1800, 200

    def __call__(self, argv, **_kw):
        if argv[1:3] == ["api", "user"]:
            return subprocess.CompletedProcess(argv, 0, "chainbot", "")
        self.used += self.status != 304
        head = (f"HTTP/2.0 {self.status} X\r\nx-ratelimit-resource: core\r\nx-ratelimit-used: {self.used}\r\n"
                f"x-ratelimit-reset: {self.reset}\r\n\r\n") if "-i" in argv else ""
        return subprocess.CompletedProcess(argv, int(self.status == 304), head + "{}", "")


class Around(unittest.TestCase):
    def setUp(self):
        os.environ["PR_CHAIN_STATE_DIR"] = str(pathlib.Path(tempfile.mkdtemp(prefix="gh743-state-")) / "state")
        github._LOGIN_MEMO.clear()
        self.account = Account()
        github.set_spawn(self.account)
        self.addCleanup(github.set_spawn, None)

    def call(self, *more, status=200):
        self.account.status = status
        github.run(["api", *more, "repos/o/r"])

    def around(self):
        return [line for line in pc.github_lines() if "around the line" in line]

    def test_calls_of_the_kit_alone_are_no_gap(self):
        for _ in range(3):
            self.call("-i")
        self.call()  # shows no counter, and is counted by both
        self.call("-i", status=304)
        self.call("-i")
        self.assertEqual(self.around(), [])

    def test_a_call_that_starts_the_real_gh_directly_is_reported(self):
        self.call("-i")
        self.account.used += 2
        self.assertEqual(self.around(), [])  # nobody has looked at the counter since
        self.call("-i")
        (line,) = self.around()
        self.assertIn("2 REST requests", line)
        self.assertIn("unknown 2", line)

    def test_what_was_used_before_the_first_look_is_not_reported(self):
        self.account.used = 4000
        self.call("-i")
        self.call("-i")
        self.assertEqual(self.around(), [])

    def test_a_new_hour_starts_a_new_comparison(self):
        self.call("-i")
        self.account.used += 5
        self.account.used, self.account.reset = 0, self.account.reset + 3600
        self.call("-i")
        self.assertEqual(self.around(), [])
        self.account.used += 1
        self.call("-i")
        self.assertIn("1 REST request ", self.around()[0])

    def test_a_typed_call_that_got_no_turn_is_named(self):
        self.call("-i")
        with self.no_room():
            self.assertNotEqual(github.turn_for_typed(["api", "repos/o/r"]), "")
        self.account.used += 3
        self.call("-i")
        (line,) = self.around()
        self.assertIn("3 REST requests", line)
        self.assertIn("gh api 1, unknown 2", line)

    def test_a_typed_call_without_a_turn_shows_also_where_the_counter_cannot(self):
        with self.no_room():
            github.turn_for_typed(["pr", "view", "1", "--json", "title"])  # GraphQL: its answers show no counter
        (line,) = self.around()
        self.assertIn("gh pr view 1", line)
        self.assertNotIn("REST", line)

    @contextlib.contextmanager
    def no_room(self):
        line = gh_line.Line(github.login_for(), github.state_dir() / "gh-limit")
        db, now = line.open(), time.time()
        db.executemany("INSERT INTO calls(pid, resource, caller, points, quota, wrote, content, started, until) "
                       "VALUES (?, 'graphql', 'x', 0, 0, 0, 0, ?, ?)", [(os.getpid(), now, now + 60)] * 1000)
        yield
        db.execute("DELETE FROM calls WHERE caller = 'x'")
        line.close()

    def test_a_file_from_before_this_step_goes_on(self):
        self.call("-i")
        line = gh_line.Line("chainbot", github.state_dir() / "gh-limit")
        db = line.open()
        for table in ("seen", "around"):
            db.execute(f"DROP TABLE {table}")
        db.execute("PRAGMA user_version = 1")
        line.close()
        self.call("-i")
        self.assertEqual(gh_line.Line("chainbot", github.state_dir() / "gh-limit").report()["calls"], 2)

    def test_an_account_that_only_typed_calls_use_is_shown_too(self):
        line = gh_line.Line("typist", github.state_dir() / "gh-limit")
        line.done(line.take(gh_line.describe(["pr", "view", "1"], "graphql", "gh"), time.time() + 5))
        line.close()
        self.assertTrue(any("typist line:" in text and "gh pr view 1" in text for text in pc.github_lines()), pc.github_lines())


if __name__ == "__main__":
    unittest.main()
