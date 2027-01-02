"""Review briefs explain red and running non-required checks without leaking log data (#774)."""
import importlib.machinery
import importlib.util
import os
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import fixture_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
HEAD = "a" * 40
MAIN = "b" * 40
OPTIONAL = "screenshot-proof"
PRIVATE_ADDRESS = f"{10}.{20}.{30}.{40}"
TOKEN = "gh" + "p_" + "a1B2" * 9


class OptionalCheckReview(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="issue774-")
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)
        env = patch.dict(os.environ, {
            "PR_CHAIN_CONFIG": fixture_config.path(),
            "KIT_WORK": str(self.root / "work"),
            "PR_CHAIN_WT_ROOT": str(self.root / "worktrees"),
        })
        env.start()
        self.addCleanup(env.stop)
        source = ROOT / "bin/pr-chain"
        loader = importlib.machinery.SourceFileLoader("pc774", str(source))
        self.pc = pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(pc)
        pc.WORK = self.root / "work"
        pc.WORK.mkdir(parents=True, exist_ok=True)
        pc.DRY = False
        pc.kit.CHECKS = ("ci/tests",)
        pc.ledger = lambda **_: None
        pc.file_followups = lambda *_: None
        pc.write_open_issues = lambda *_: None
        pc.public_pr_body = lambda *_: ""
        pc.issues_text = lambda *_: "Issue names screenshot-proof as a required check."
        pc.pr_info = lambda *_: {
            "state": "OPEN", "isCrossRepository": False, "headRefName": "topic",
            "headRefOid": HEAD, "title": "fixture", "body": "", "author": {"login": "owner"},
            "files": [], "closingIssuesReferences": [],
        }
        pc.branch_head = lambda *_: HEAD
        pc.fetch = lambda *_: MAIN
        pc.needs_main = lambda *_: False
        pc.contains_main = lambda *_: True
        pc.make_wt = lambda wt, _head: pathlib.Path(wt).mkdir(parents=True, exist_ok=True)
        pc.read_only_worktree_changed = lambda *_: False
        pc.drop_wt = lambda *_: None
        pc.gh_client = lambda: SimpleNamespace(checks=lambda _head, max_age=0: self.rollup)
        self.log_calls = []
        self.log = "".join((
            "screenshot-proof\tCapture screenshot\t2026-12-23T22:15:15.0Z FAIL tests/capture.py\n",
            f"screenshot-proof\tCapture screenshot\t2026-12-23T22:15:16.0Z {TOKEN}\n",
            f"screenshot-proof\tCapture screenshot\t2026-12-23T22:15:17.0Z callback to {PRIVATE_ADDRESS}\n",
            "screenshot-proof\tCapture screenshot\t2026-12-23T22:15:18.0Z ##[error]Process completed with exit code 1.\n",
        ))

        def run_view(*args, **_kwargs):
            if args[:3] == ("gh", "run", "view"):
                self.log_calls.append(args)
                return SimpleNamespace(returncode=0, stdout=self.log, stderr="")
            return SimpleNamespace(returncode=0, stdout=HEAD, stderr="")

        pc.sh = run_view
        self.red_check()

    def red_check(self):
        self.rollup = [
            {"__typename": "CheckRun", "name": "ci/tests", "status": "COMPLETED", "conclusion": "SUCCESS",
             "databaseId": 101, "detailsUrl": "https://example.invalid/actions/runs/9001/job/101"},
            {"__typename": "CheckRun", "name": OPTIONAL, "status": "COMPLETED", "conclusion": "FAILURE",
             "databaseId": 103, "detailsUrl": "https://example.invalid/actions/runs/9003/job/103"},
        ]

    def review_brief(self, response=None):
        seen = {"briefs": []}
        default = (f"FAIL\nhead {HEAD}\nAccepts:\n- `{OPTIONAL}` red failure - met by bin/pr-chain:1 - proven by this test\n"
                   f"Optional check decisions:\n- `{OPTIONAL}` — caused by this pull request: it covers the changed screenshot script.\n"
                   f"Commands:\n- focused review\nNot read: none\n"
                   f"Findings:\n- P1 bin/capture.py:1 - `{OPTIONAL}` failed - changed screenshot script - focused review\n"
                   "Follow-up: none\n")
        responses = iter(response or [default])

        def run_agent(_role, _model, brief_path, _cwd, outdir, _pr):
            seen["briefs"].append(pathlib.Path(brief_path).read_text())
            pathlib.Path(outdir, "verdict.md").write_text(next(responses))
            return {"rc": 0}

        self.pc.run_agent = run_agent
        result = self.pc.review(774, 1, "review", "reviewer", False)
        return result, seen["briefs"]

    def test_review_brief_names_failed_step_and_sanitizes_log_tail(self):
        result, briefs = self.review_brief()
        brief = briefs[0]
        self.assertEqual(result[0], "FAIL")
        self.assertTrue("Non-required checks" in brief, "CI evidence omitted red optional checks")
        self.assertIn(OPTIONAL, brief)
        self.assertIn("Capture screenshot", brief)
        self.assertIn("FAIL tests/capture.py", brief)
        self.assertNotIn(TOKEN, brief)
        self.assertNotIn(PRIVATE_ADDRESS, brief)
        self.assertEqual(len(self.log_calls), 1)

    def test_review_brief_redacts_unconfigured_temp_runner_paths(self):
        private_path = "/tmp/self-hosted-runner-7/private/build/output.log"
        self.log = "".join((
            "screenshot-proof\tCapture screenshot\t2026-12-23T22:15:15.0Z FAIL tests/capture.py\n",
            f"screenshot-proof\tCapture screenshot\t2026-12-23T22:15:16.0Z failed writing {private_path}\n",
            "screenshot-proof\tCapture screenshot\t2026-12-23T22:15:18.0Z ##[error]Process completed with exit code 1.\n",
        ))
        _result, briefs = self.review_brief()
        self.assertNotIn(private_path, briefs[0])

    def test_running_optional_check_is_named_without_waiting_for_a_log(self):
        self.rollup[1].update(status="IN_PROGRESS", conclusion=None)
        _result, briefs = self.review_brief()
        self.assertIn("running", briefs[0])
        self.assertIn(OPTIONAL, briefs[0])
        self.assertEqual(self.log_calls, [])

    def test_in_progress_checkrun_with_no_conclusion_is_listed_as_running(self):
        self.rollup[1].update(status="IN_PROGRESS", conclusion=None)
        evidence, attention = self.pc.ci_evidence(HEAD, include_attention=True)
        self.assertIn(f"- `{OPTIONAL}`: running", evidence)
        self.assertEqual(attention, [{"name": OPTIONAL, "state": "running"}])
        self.assertEqual(self.log_calls, [])

    def test_red_status_context_reads_actions_log_from_target_url(self):
        self.rollup = [{"__typename": "StatusContext", "context": OPTIONAL, "state": "FAILURE",
                        "targetUrl": "https://github.com/owner/repo/actions/runs/9003/job/103"}]
        evidence, _attention = self.pc.ci_evidence(HEAD, include_attention=True)
        self.assertIn("Failed step: `Capture screenshot`", evidence)
        self.assertIn("FAIL tests/capture.py", evidence)
        self.assertEqual(len(self.log_calls), 1)

    def test_no_attention_checks_has_no_optional_section(self):
        self.rollup[1].update(status="COMPLETED", conclusion="SUCCESS")
        _result, briefs = self.review_brief()
        self.assertNotIn("Non-required checks", briefs[0])
        self.assertEqual(self.log_calls, [])

    def test_verdict_omitting_red_check_is_sent_back_once(self):
        first = f"PASS\nhead {HEAD}\nAccepts: complete\nFindings:\nnone\n"
        second = (f"FAIL\nhead {HEAD}\nAccepts:\n- `{OPTIONAL}` failure - met by bin/pr-chain:1 - proven by this test\n"
                  f"Optional check decisions:\n- `{OPTIONAL}` — caused by this pull request: it covers the changed screenshot script.\n"
                  f"Findings:\n- P1 bin/capture.py:1 - `{OPTIONAL}` failed - changed screenshot script - focused review\n")
        _result, briefs = self.review_brief([first, second])
        self.assertEqual(len(briefs), 2)
        self.assertIn("complete", briefs[1].casefold())

    def test_verdict_missing_generic_issue_acceptance_is_sent_back_once(self):
        self.pc.issues_text = lambda *_: "Acceptance: include the exact failed step for each red check."
        first = (f"PASS\nhead {HEAD}\nOptional check decisions:\n"
                 f"- `{OPTIONAL}` — unrelated: this workflow only checks fixture assets.\n"
                 "Commands:\n- focused review\nNot read: none\nFindings:\nnone\nFollow-up: none\n")
        second = (f"PASS\nhead {HEAD}\nAccepts:\n- failed step evidence - met by bin/pr-chain:1 - proven by this test\n"
                  f"Optional check decisions:\n- `{OPTIONAL}` — unrelated: this workflow only checks fixture assets.\n"
                  "Commands:\n- focused review\nNot read: none\nFindings:\nnone\nFollow-up: none\n")
        _result, briefs = self.review_brief([first, second])
        self.assertEqual(len(briefs), 2)
        self.assertIn("incomplete verdict", briefs[1].casefold())

    def test_pr_caused_issue_named_check_without_finding_is_retried(self):
        first = (f"PASS\nhead {HEAD}\nAccepts:\n- `{OPTIONAL}` failure - proven by test\n"
                 f"Optional check decisions:\n- `{OPTIONAL}` — caused by this pull request: it covers the changed script.\n"
                 "Findings:\nnone\n")
        second = (f"FAIL\nhead {HEAD}\nAccepts:\n- `{OPTIONAL}` failure - met by bin/pr-chain:1 - proven by this test\n"
                  f"Optional check decisions:\n- `{OPTIONAL}` — caused by this pull request: it covers the changed script.\n"
                  f"Findings:\n- P1 bin/capture.py:1 - `{OPTIONAL}` failed - changed script - focused review\n")
        _result, briefs = self.review_brief([first, second])
        self.assertEqual(len(briefs), 2)

    def test_issue_acceptance_for_red_check_is_required_and_retried(self):
        first = (f"FAIL\nhead {HEAD}\nAccepts: NOT MET\nOptional check decisions:\n"
                 f"- `{OPTIONAL}` — caused by this pull request: it covers the changed script.\n"
                 f"Findings:\n- P1 bin/capture.py:1 - `{OPTIONAL}` failed - changed script - focused review\n")
        second = (f"FAIL\nhead {HEAD}\nAccepts:\n- `{OPTIONAL}` failure - met by bin/pr-chain:1 - proven by this test\n"
                  f"Optional check decisions:\n- `{OPTIONAL}` — caused by this pull request: it covers the changed script.\n"
                  f"Findings:\n- P1 bin/capture.py:1 - `{OPTIONAL}` failed - changed script - focused review\n")
        _result, briefs = self.review_brief([first, second])
        self.assertEqual(len(briefs), 2)

    def test_issue_acceptance_for_red_check_without_proof_is_retried(self):
        first = (f"FAIL\nhead {HEAD}\nAccepts:\n- `{OPTIONAL}` failure - met by bin/pr-chain:1\n"
                 f"Optional check decisions:\n- `{OPTIONAL}` — caused by this pull request: it covers the changed script.\n"
                 f"Findings:\n- P1 bin/capture.py:1 - `{OPTIONAL}` failed - changed script - focused review\n")
        second = (f"FAIL\nhead {HEAD}\nAccepts:\n- `{OPTIONAL}` failure - met by bin/pr-chain:1 - proven by this test\n"
                  f"Optional check decisions:\n- `{OPTIONAL}` — caused by this pull request: it covers the changed script.\n"
                  f"Findings:\n- P1 bin/capture.py:1 - `{OPTIONAL}` failed - changed script - focused review\n")
        _result, briefs = self.review_brief([first, second])
        self.assertEqual(len(briefs), 2)
        self.assertIn("incomplete verdict", briefs[1].casefold())

    def test_generic_issue_word_does_not_name_unrelated_check(self):
        verdict = (f"PASS\nhead {HEAD}\nAccepts:\n- behavior - met by x.py:1 - proven by test\n"
                   "Optional check decisions:\n- `test` — unrelated: this check runs an unrelated package audit.\n"
                   "Commands:\n- focused check\nNot read: none\nFindings:\nnone\nFollow-up: none\n")
        missing = self.pc.missing_optional_check_reviews(
            verdict, [{"name": "test", "state": "red"}], "Regression test: validate the affected behavior."
        )
        self.assertEqual(missing, [])

    def test_review_prompt_requires_a_decision_for_each_red_check(self):
        prompt = (ROOT / "chain/prompts/review.md").read_text()
        self.assertIn("caused by this pull request", prompt)
        self.assertIn("also red on the base", prompt)
        self.assertIn("unrelated", prompt)


if __name__ == "__main__":
    unittest.main()
