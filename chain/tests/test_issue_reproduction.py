"""A builder's cannot-reproduce result gets an independent, visible verification."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
_tmp = tempfile.TemporaryDirectory(prefix="issue-reproduction-")
os.environ["KIT_WORK"] = _tmp.name
os.environ["PR_CHAIN_WT_ROOT"] = str(pathlib.Path(_tmp.name) / "wt")
loader = importlib.machinery.SourceFileLoader("pc_issue_reproduction", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

ISSUE = {
    "number": 452,
    "title": "A flaky test cannot reproduce",
    "body": "Run `chain/tests/test_flaky.py`; the test fails intermittently.",
    "state": "OPEN",
}
BASE = "a" * 40
BUILDER_REPORT = """## Reproduction attempt
Command: python -B chain/tests/test_flaky.py
Output: 1 passed
BLOCKED cannot reproduce
"""


def verifier_report(result, passed, failed):
    return f"""## Commit
{BASE}
## Commands run
Command: python -B chain/tests/test_flaky.py
Output: test command completed
## Test runs
Test command: python -B chain/tests/test_flaky.py
Runs: 20
Passed: {passed}
Failed: {failed}
## Result
{result}
{result}
"""


class IssueReproduction(unittest.TestCase):
    def run_issue(self, verification_result):
        with tempfile.TemporaryDirectory() as raw_tmp:
            root = pathlib.Path(raw_tmp)
            work = pathlib.Path(os.environ["KIT_WORK"])
            state_path = work / "issues/452/STATE.json"
            state_path.unlink(missing_ok=True)
            checkout = root / "checkout"
            wt_root = root / "wt"
            roles, briefs, commands = [], [], []
            build_runs = 0

            def shell(*args, **kwargs):
                commands.append(args)
                output = BASE if "rev-parse" in args else ""
                code = 1 if "show-ref" in args else 0
                return subprocess.CompletedProcess(args, code, output, "")

            def agent(role, model, brief, cwd, outdir, key):
                nonlocal build_runs
                roles.append(role)
                brief_text = pathlib.Path(brief).read_text(encoding="utf-8")
                briefs.append((role, brief_text))
                output_dir = pathlib.Path(outdir)
                output_dir.mkdir(parents=True, exist_ok=True)
                if role == "build":
                    build_runs += 1
                    report = BUILDER_REPORT if build_runs == 1 else "BLOCKED cannot reproduce\n"
                    (output_dir / "build-report.md").write_text(report, encoding="utf-8")
                elif role == "review":
                    report = verifier_report(verification_result, 19 if verification_result == "REPRODUCED" else 20,
                                             1 if verification_result == "REPRODUCED" else 0)
                    (output_dir / "repro-report.md").write_text(report, encoding="utf-8")
                return {"rc": 0, "secs": 60}

            def issue_data(*args):
                return [] if args[:2] == ("pr", "list") else ISSUE

            with (
                patch.multiple(
                    pc,
                    WORK=work,
                    WT_ROOT=wt_root,
                    CHECKOUT=checkout,
                    STOPFILE=root / "STOP",
                    NO_BUILD=root / "NO-BUILD",
                    DRY=False,
                ),
                patch.object(pc, "sh", side_effect=shell),
                patch.object(pc, "gh_json", side_effect=issue_data),
                patch.object(pc, "claim", return_value=True),
                patch.object(pc, "release"),
                patch.object(pc, "make_wt"),
                patch.object(pc, "drop_wt"),
                patch.object(pc, "wt_for", side_effect=lambda path: wt_root / pathlib.Path(path).name),
                patch.object(pc, "preflight_issue", return_value="build"),
                patch.object(pc, "run_agent", side_effect=agent),
                patch.object(pc, "ledger"),
            ):
                status = pc.build_issue(452, SimpleNamespace(build_model="fixture", review_model="fixture"))
                state = json.loads((work / "issues/452/STATE.json").read_text(encoding="utf-8"))
                issue_comments = [call for call in commands if call[:3] == ("gh", "issue", "comment")]
                issue_labels = [call for call in commands if call[:3] == ("gh", "issue", "edit")]
                issue_closes = [call for call in commands if call[:3] == ("gh", "issue", "close")]
                return status, state, issue_comments, issue_labels, issue_closes, roles, briefs

    def test_not_reproduced_is_parked_with_evidence_and_board_result(self):
        status, state, comments, labels, closes, roles, _briefs = self.run_issue("NOT REPRODUCED")

        self.assertEqual(roles, ["build", "review"])
        self.assertEqual(status, "BLOCKED")
        self.assertEqual(state["verification"]["result"], "NOT REPRODUCED")
        self.assertEqual(state["verification"]["attempt"], 1)
        self.assertEqual(state["verification"]["passed"], 20)
        self.assertEqual(state["verification"]["failed"], 0)
        self.assertTrue(any("--add-label" in call and "status/needs-repro" in call for call in labels))
        self.assertFalse(closes)
        self.assertEqual(len(comments), 1)
        comment = comments[0][comments[0].index("--body") + 1]
        self.assertIn("chain/tests/test_flaky.py", comment)
        self.assertIn("Output: 1 passed", comment)
        self.assertIn(BASE, comment)
        self.assertIn("20 passed, 0 failed", comment)
        self.assertNotIn("BLOCKED cannot reproduce\n", comment)

        board_loader = importlib.machinery.SourceFileLoader("board_issue_reproduction", str(ROOT / "bin/pr-chain-board"))
        board = importlib.util.module_from_spec(importlib.util.spec_from_loader(board_loader.name, board_loader))
        board_loader.exec_module(board)
        board.WORK = pathlib.Path(os.environ["KIT_WORK"])
        board_issue = board.issue_chain(452)
        self.assertEqual(board_issue["verification"]["result"], "NOT REPRODUCED")
        self.assertEqual(board_issue["verification"]["attempt"], 1)
        page = (ROOT / "chain/board/issues.html").read_text(encoding="utf-8")
        self.assertIn("verification", page)
        self.assertIn("test_runs", page)

    def test_reproduced_failure_runs_builder_again_with_evidence(self):
        status, _state, _comments, labels, _closes, roles, briefs = self.run_issue("REPRODUCED")

        self.assertEqual(roles, ["build", "review", "build"])
        self.assertEqual(status, "BUILD-FAILED")
        second_build = [text for role, text in briefs if role == "build"][1]
        self.assertIn("Independent reproduction", second_build)
        self.assertIn("REPRODUCED", second_build)
        self.assertFalse(any("status/needs-repro" in call for call in labels))

    def test_reproduction_settings_default_to_twenty_runs_and_leave_issues_open(self):
        self.assertEqual(pc.CFG.issue_reproduction_test_runs, 20)
        self.assertFalse(pc.CFG.close_unreproduced_issues)


if __name__ == "__main__":
    unittest.main()
