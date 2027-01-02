"""A merge test that main could not finish on this host within 7 days is left to required CI without a run (#1316)."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import test_issue_781_fold_main_red as main_red  # noqa: E402  its small repository with a pull request and a fold

ROOT = Path(__file__).resolve().parents[2]
SLOW = "tests/test_a.py"
LIMIT = "timed out after 1800 s"


def ago(days):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - days * 86400))


class Fold(unittest.TestCase):
    def setUp(self):
        self.repo = main_red.FoldMainRed()
        self.repo.setUp()
        self.addCleanup(self.repo.doCleanups)
        self.repo.env["PR_CHAIN_KNOWN_SLOW"] = json.dumps({SLOW: "2027-01-01T20:06:19"})

    def test_it_is_not_started_on_the_pull_request_or_on_main(self):
        r = self.repo.fold({SLOW: main_red.script("main", "sys.exit(0)")},
                           {SLOW: main_red.script("feature", "sys.exit(0)")})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(self.repo.log.exists(), "the file was started")
        (event,) = self.repo.events(r, "fold-main-red")
        self.assertEqual((event["test"], event["first"]), (SLOW, "not run"))
        self.assertIn("2027-01-01T20:06:19", event["main"])
        self.assertFalse(event["main"].startswith("timed out"), "this row would make the file known for another 7 days")
        self.assertEqual(self.repo.pushed(), self.repo.git("rev-parse", "HEAD", cwd=self.repo.train))

    def test_the_other_changed_tests_still_run(self):
        r = self.repo.fold({SLOW: main_red.script("main", "sys.exit(0)")},
                           {SLOW: main_red.script("feature", "sys.exit(0)"),
                            "tests/test_b.py": main_red.script("b", "sys.exit(9)")})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(set(self.repo.runs()), {"b"})
        self.assertEqual([e["test"] for e in self.repo.events(r, "fold-test-result")], ["tests/test_b.py"])


class Ledger(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        work = Path(tmp.name) / "work"
        work.mkdir()
        os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(work), PR_CHAIN_WT_ROOT=str(Path(tmp.name) / "wt"))
        loader = importlib.machinery.SourceFileLoader("pc_1316", str(ROOT / "bin/pr-chain"))
        cls.pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(cls.pc)

    def setUp(self):
        self.pc.LEDGER.unlink(missing_ok=True)

    def rows(self, *rows):
        self.pc.LEDGER.write_text("".join(
            json.dumps({"pr": 7, "stage": "fold-main-red", "test": SLOW, "first": "FAILED", "main": LIMIT, **row}) + "\n"
            for row in rows))

    def known(self):
        """What a fold of a pull request hands to fold.py."""
        pc, envs = self.pc, []

        def sh(*cmd, **kwargs):
            if any(str(part).endswith("fold.py") for part in cmd):
                envs.append(kwargs["env"])
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        pc.sh, pc.fetch, pc.branch_head, pc.pr_info = sh, lambda info: "main", lambda info: "head", lambda pr: {}
        pc.needs_main, pc.heal_train = lambda head, main: True, lambda train: None
        self.assertEqual(pc.fold(7, {"isCrossRepository": False, "headRefOid": "head"}), "head")
        (env,) = envs
        return json.loads(env["PR_CHAIN_KNOWN_SLOW"])

    def test_a_row_from_yesterday_counts(self):
        yesterday = ago(1)
        self.rows({"ts": ago(3)}, {"ts": yesterday})
        self.assertEqual(self.known(), {SLOW: yesterday})

    def test_after_a_week_the_file_is_tried_again(self):
        self.rows({"ts": ago(8)})
        self.assertEqual(self.known(), {})

    def test_a_row_that_only_says_not_run_does_not_renew_it(self):
        self.rows({"ts": ago(8)}, {"ts": ago(1), "first": "not run", "main": "not run: timed out here before"})
        self.assertEqual(self.known(), {})

    def test_a_real_failure_on_main_changes_nothing(self):
        self.rows({"ts": ago(1), "main": "exit 7"})
        self.assertEqual(self.known(), {})

    def test_no_ledger_and_a_torn_line_stop_nothing(self):
        self.assertEqual(self.known(), {})
        self.pc.LEDGER.write_text('{"stage": "fold-main-red", "te\n[]\n{"stage": "fold-main-red"}\n')
        self.assertEqual(self.known(), {})


if __name__ == "__main__":
    unittest.main()
