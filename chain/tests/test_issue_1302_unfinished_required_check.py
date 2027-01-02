"""A reviewer is told that pr-chain waits for a required check that still runs, so it gives no FAIL for it (#1302)."""
import importlib.machinery
import importlib.util
import os
import pathlib
import sys
import tempfile
import unittest

import fixture_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRATCH = tempfile.TemporaryDirectory(prefix="pr-chain-1302-")
unittest.addModuleCleanup(SCRATCH.cleanup)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(pathlib.Path(SCRATCH.name) / "work")
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("prchain_issue_1302", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue_1302", loader))
sys.modules["prchain_issue_1302"] = pc
loader.exec_module(pc)

HEAD = "a" * 40
WAITS = "no reason for FAIL"


def run(name, status="COMPLETED", conclusion="SUCCESS"):
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion, "databaseId": 1,
            "startedAt": "2027-01-02T10:00:00Z", "detailsUrl": "https://example.invalid/actions/runs/9/job/1"}


class UnfinishedRequiredCheckTest(unittest.TestCase):
    def evidence(self, *rollup, reviewer=True):
        pc.kit.CHECKS = ("ci/tests", "ci/lint")
        pc.gh_client = lambda: type("Client", (), {"checks": lambda _self, _sha, max_age=15: list(rollup)})()
        pc.ci_check_log = lambda _check: ("unavailable", [])
        text = pc.ci_evidence(HEAD, include_attention=reviewer)
        return text[0] if reviewer else text

    def waiting(self, text):
        return next((line for line in text.splitlines() if WAITS in line), "")

    def test_a_collecting_check_whose_parts_still_run(self):
        line = self.waiting(self.evidence(run("ci/lint"), run("ci/tests (amber)", "IN_PROGRESS", "")))
        self.assertIn("`ci/tests`", line)
        self.assertNotIn("`ci/lint`", line)
        self.assertIn("merges only when every required check is green", line)

    def test_a_required_check_that_runs_itself(self):
        self.assertIn("`ci/tests`", self.waiting(self.evidence(run("ci/lint"), run("ci/tests", "QUEUED", ""))))

    def test_nothing_is_said_when_all_are_green(self):
        self.assertEqual(self.waiting(self.evidence(run("ci/lint"), run("ci/tests"), run("extra", "IN_PROGRESS", ""))), "")

    def test_a_red_required_check_is_never_excused(self):
        self.assertEqual(self.waiting(self.evidence(run("ci/lint"), run("ci/tests", conclusion="FAILURE"),
                                                    run("extra", "IN_PROGRESS", ""))), "")

    def test_a_check_that_never_appeared_is_not_excused_once_nothing_runs(self):
        text = self.evidence(run("ci/lint"), run("extra"))
        self.assertEqual(self.waiting(text), "")
        self.assertIn("- `ci/tests` (required): status `MISSING`", text)

    def test_a_fixer_gets_the_same_text_as_before(self):
        self.assertEqual(self.waiting(self.evidence(run("ci/tests", "IN_PROGRESS", ""), reviewer=False)), "")


if __name__ == "__main__":
    unittest.main()
