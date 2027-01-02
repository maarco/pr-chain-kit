"""#791: a builder that could not run the steps leaves the issue open; only a tried and failed reproduction closes it."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
_tmp = tempfile.TemporaryDirectory(prefix="pr-chain-791-")
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = _tmp.name
os.environ["PR_CHAIN_WT_ROOT"] = str(Path(_tmp.name) / "wt")
loader = importlib.machinery.SourceFileLoader("pc_791", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

TRIED = ("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Press Save at 390px | Result: not reproduced\n\n"
         "## Not done\nnone\n\n")


class CouldNotRun(unittest.TestCase):
    def build(self, report, issue_body=None):
        """Build issue 791 with a builder that writes this report; return (saved state, `gh issue close` calls)."""
        if issue_body is None:
            issue_body = "## Steps to reproduce\n1. Press Save at 390px.\n"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            issue = {"number": 791, "title": "Example", "body": issue_body, "state": "OPEN"}
            calls = []

            def sh(*args, **_kwargs):
                calls.append(args)
                return subprocess.CompletedProcess(args, 1 if "show-ref" in args else 0, "b" * 40 if "rev-parse" in args else "", "")

            def agent(_role, _model, _brief, _wt, directory, _key):
                (directory / "build-report.md").write_text(report)
                return {"rc": 0, "secs": 100}

            owner = SimpleNamespace(kind="issue", number=791, supervisor=None,
                                    snapshot=SimpleNamespace(record=SimpleNamespace(owned_branch_ref="refs/heads/fix/issue-791-example")))
            with (patch.multiple(pc, WORK=root / "work", WT_ROOT=root / "wt", CHECKOUT=root / "checkout", STOPFILE=root / "STOP",
                                 NO_BUILD=root / "NO-BUILD", DRY=False, SHARED_OWNER=owner),
                  patch.object(pc, "sh", side_effect=sh),
                  patch.object(pc, "gh_json", side_effect=lambda *a: [] if a[:2] == ("pr", "list") else issue),
                  patch.object(pc, "release"), patch.object(pc, "make_wt"), patch.object(pc, "drop_wt"),
                  patch.object(pc, "preflight_issue", return_value="build"), patch.object(pc, "run_agent", side_effect=agent),
                  patch.object(pc, "ledger"), patch.object(pc, "post_issue_handoff_comment")):
                self.assertEqual(pc.build_issue(791, SimpleNamespace(build_model="stub")), "BUILD-FAILED")
            state = json.loads((root / "work/issues/791/STATE.json").read_text())
        return state, [call for call in calls if call[:3] == ("gh", "issue", "close")]

    def test_steps_that_could_not_be_run_leave_the_issue_open(self):
        state, closed = self.build(TRIED + "BLOCKED cannot run here: the steps start a service")
        self.assertEqual(closed, [])
        self.assertIn("cannot run here: the steps start a service", state["why"], "the reason reaches the comment on the issue")

    def test_a_reason_after_cannot_reproduce_leaves_the_issue_open(self):
        """Every report that added words to this ending so far named something the builder could not run."""
        _state, closed = self.build(TRIED + "BLOCKED cannot reproduce the screenshot without starting forbidden services")
        self.assertEqual(closed, [])

    def test_no_listed_attempt_leaves_the_issue_open(self):
        for checks in ("", "## Checks run\n\n", "## Checks run\nNone.\n\n", "## Checks run\nTest commit: none; fix commit: none.\n\n",
                       "## Checks run\n- No test or fix commits were created.\n\n",
                       "## Checks run\nNo commands were run because the service is unavailable.\n\n",
                       "## Checks run\n- Not run: this needs a phone.\n\n"):
            with self.subTest(checks=checks):
                self.assertEqual(self.build(checks + "## Not done\nnothing\n\nBLOCKED cannot reproduce")[1], [])
                self.assertEqual(self.build(checks + "BLOCKED cannot reproduce")[1], [], "the ending itself is no attempt")

    def test_required_device_without_attempt_leaves_the_issue_open(self):
        report = ("## Checks run\nRunner is Linux; the issue requires an iPhone.\n\n"
                  "BLOCKED cannot reproduce")
        self.assertEqual(self.build(report)[1], [])

    def test_attempt_that_only_describes_runner_leaves_the_issue_open(self):
        report = ("## Checks run\nAttempt: Runner is Linux; the issue requires an iPhone.\n\n"
                  "BLOCKED cannot reproduce")
        self.assertEqual(self.build(report)[1], [])

    def test_could_not_run_is_not_a_reproduction_attempt(self):
        report = "## Checks run\nCould not run the reproduction because the service is forbidden.\n\nBLOCKED cannot reproduce"
        self.assertEqual(self.build(report)[1], [])

    def test_attempt_line_that_says_reproduction_was_not_run_does_not_close(self):
        report = ("## Checks run\nAttempt: Could not start the required service; reproduction was not run.\n\n"
                  "BLOCKED cannot reproduce")
        self.assertEqual(self.build(report)[1], [])

    def test_attempt_that_explicitly_says_action_was_not_done_does_not_close(self):
        report = ("## Checks run\nAttempt: I did not press Save at 390px; no failure appeared.\n\n"
                  "BLOCKED cannot reproduce")
        self.assertEqual(self.build(report)[1], [])

    def test_unavailable_service_is_not_a_reproduction_attempt(self):
        report = ("## Checks run\nThe service is unavailable, so the reproduction could not be tried.\n\n"
                  "BLOCKED cannot reproduce")
        self.assertEqual(self.build(report)[1], [])

    def test_environment_that_does_not_allow_starting_service_is_not_an_attempt(self):
        report = ("## Checks run\nThe environment does not allow starting the required service.\n\n"
                  "## Not done\nThe required service could not be started.\n\nBLOCKED cannot reproduce")
        self.assertEqual(self.build(report)[1], [])

    def test_reading_code_is_not_a_reproduction_attempt(self):
        report = ("## Checks run\nRead the code, but could not reproduce the report without starting the forbidden service.\n\n"
                  "BLOCKED cannot reproduce")
        self.assertEqual(self.build(report)[1], [])

    def test_code_and_runner_inspection_are_not_reproduction_attempts(self):
        for attempt in ("Opened the source file and saw no failure.",
                        "Ran grep through the implementation; no errors appeared.",
                        "Opened the runner log; no failure appeared."):
            with self.subTest(attempt=attempt):
                report = f"## Checks run\nAttempt: {attempt}\n\nBLOCKED cannot reproduce"
                self.assertEqual(self.build(report)[1], [])

    def test_a_real_action_from_an_unrelated_page_does_not_close_the_issue(self):
        report = "## Checks run\nAttempt: Clicked the account menu; no errors appeared.\n\nBLOCKED cannot reproduce"
        issue_body = "## Steps to reproduce\n1. Start the service and request /api/cart.\n"
        self.assertEqual(self.build(report, issue_body)[1], [])

    def test_the_wrong_control_does_not_match_an_issue_step(self):
        report = "## Checks run\nAttempt: Pressed Delete at 390px; no failure appeared.\n\nBLOCKED cannot reproduce"
        self.assertEqual(self.build(report)[1], [])
        issue_body = "## Steps to reproduce\n1. Open the profile form and press Save at 390px.\n"
        report = ("## Checks run\nAttempt: Pressed Save at 390px on the browser's Downloads page instead of the profile form; "
                  "no errors appeared.\n\nBLOCKED cannot reproduce")
        cases = [(report, issue_body),
                 ("## Checks run\nAttempt: Pressed Save at 820px; no errors appeared.\n\nBLOCKED cannot reproduce",
                  "## Steps to reproduce\n1. Press Save at 390px.\n"),
                 ("## Checks run\nAttempt: Pressed Save at 390px on a different page; no errors appeared.\n\nBLOCKED cannot reproduce",
                  "## Steps to reproduce\n1. Press Save at 390px.\n"),
                 ("## Checks run\nAttempt: Opened the profile form; no failure appeared.\n\nBLOCKED cannot reproduce",
                  "## Steps to reproduce\n1. Open the profile form.\n2. Press Save at 390px.\n")]
        for report, issue_body in cases:
            with self.subTest(report=report):
                self.assertEqual(self.build(report, issue_body)[1], [])

    def test_commit_metadata_without_an_attempt_does_not_close(self):
        report = ("## Checks run\nThe test commit abc and fix commit def were created; no commands were run."
                  "\n\nBLOCKED cannot reproduce")
        self.assertEqual(self.build(report)[1], [])

    def test_negative_result_after_a_real_attempt_still_counts(self):
        report = ("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Press Save at 390px | "
                  "Result: not reproduced\n\n## Not done\nnone\n\nBLOCKED cannot reproduce")
        self.assertEqual(len(self.build(report)[1]), 1)

    def test_unrelated_report_text_cannot_override_the_close_receipt(self):
        reports = (
            ("## Evidence\nThe service could not be started; Save was not pressed.\n\n"
             + TRIED + "BLOCKED cannot reproduce"),
            (TRIED + "## Evidence\nThe service could not be started; Save was not pressed.\n\n"
             "BLOCKED cannot reproduce"),
        )
        for report in reports:
            with self.subTest(report=report):
                self.assertEqual(self.build(report)[1], [])

    def test_structured_results_cannot_contradict_the_action_or_target(self):
        cases = (
            (("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Press Save at 390px | "
              "Result: reproduced\n\n## Not done\nnone\n\nBLOCKED cannot reproduce"),
             "## Steps to reproduce\n1. Press Save at 390px.\n"),
            (("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Press Save at 390px | "
              "Result: I did not press Save at 390px; no failure appeared.\n\nBLOCKED cannot reproduce"),
             "## Steps to reproduce\n1. Press Save at 390px.\n"),
            (("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Open the profile form and press Save at 390px | "
              "Result: I did it on the Downloads page instead; no errors appeared.\n\nBLOCKED cannot reproduce"),
             "## Steps to reproduce\n1. Open the profile form and press Save at 390px.\n"),
            (("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Open the profile form and press Save at 390px | "
              "Result: I read the source and saw no failure.\n\nBLOCKED cannot reproduce"),
             "## Steps to reproduce\n1. Open the profile form and press Save at 390px.\n"),
            (("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Open the profile form and press Save at 390px | "
              "Result: The browser's Downloads page was active at the time; no errors appeared.\n\nBLOCKED cannot reproduce"),
             "## Steps to reproduce\n1. Open the profile form and press Save at 390px.\n"),
        )
        for report, issue in cases:
            with self.subTest(report=report):
                self.assertEqual(self.build(report, issue)[1], [])

    def test_passive_action_denial_and_same_word_wrong_target_do_not_close(self):
        cases = (
            (("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Press Save at 390px | "
              "Result: Save was never pressed; no failure appeared.\n\nBLOCKED cannot reproduce"),
             "## Steps to reproduce\n1. Press Save at 390px.\n"),
            (("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Open the profile form and press Save at 390px | "
              "Result: The profile page was active; no errors appeared.\n\nBLOCKED cannot reproduce"),
             "## Steps to reproduce\n1. Open the profile form and press Save at 390px.\n"),
        )
        for report, issue in cases:
            with self.subTest(report=report):
                self.assertEqual(self.build(report, issue)[1], [])

    def test_general_action_absence_phrases_do_not_close(self):
        issue = "## Steps to reproduce\n1. Press Save at 390px.\n"
        results = ("The Save action never took place; no failure appeared.",
                   "The attempt was not carried out; no failure appeared.",
                   "The Save step was skipped; no failure appeared.")
        for result in results:
            report = ("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Press Save at 390px | "
                      f"Result: {result}\n\nBLOCKED cannot reproduce")
            with self.subTest(result=result):
                self.assertEqual(self.build(report, issue)[1], [])

    def test_generic_never_attempted_result_does_not_close(self):
        issue = "## Steps to reproduce\n1. Verify the settings page.\n"
        report = ("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Verify the settings page. | "
                  "Result: I never attempted the step; no failure appeared.\n\nBLOCKED cannot reproduce")
        self.assertEqual(self.build(report, issue)[1], [])

    def test_refused_prevented_and_skipped_actions_do_not_close(self):
        issue = "## Steps to reproduce\n1. Press Save at 390px.\n"
        results = ("I would not press Save; no failure appeared.",
                   "I was prevented from pressing Save; no failure appeared.",
                   "I refrained from pressing Save; no failure appeared.",
                   "The Save action was ignored; no failure appeared.",
                   "I skipped the action; no failure appeared.")
        for result in results:
            report = ("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Press Save at 390px | "
                      f"Result: {result}\n\nBLOCKED cannot reproduce")
            with self.subTest(result=result):
                self.assertEqual(self.build(report, issue)[1], [])

    def test_untouched_and_no_user_action_results_do_not_close(self):
        issue = "## Steps to reproduce\n1. Press Save at 390px.\n"
        results = ("Save was completely untouched; no failure appeared.",
                   "No user action occurred; no failure appeared.",
                   "Nothing was done; no failure appeared.")
        for result in results:
            report = ("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Press Save at 390px | "
                      f"Result: {result}\n\nBLOCKED cannot reproduce")
            with self.subTest(result=result):
                self.assertEqual(self.build(report, issue)[1], [])

    def test_a_missing_action_target_is_not_a_completed_attempt(self):
        report = ("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Press Save | "
                  "Result: Save did not exist; no failure appeared.\n\n"
                  "## Not done\nnone\n\nBLOCKED cannot reproduce")
        issue = "## Steps to reproduce\n1. Press Save.\n"
        self.assertEqual(self.build(report, issue)[1], [])

    def test_a_nonempty_not_done_section_prevents_closure(self):
        report = ("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Press Save | Result: not reproduced\n\n"
                  "## Not done\n1. Press Save was not attempted.\n\nBLOCKED cannot reproduce")
        issue = "## Steps to reproduce\n1. Press Save.\n"
        self.assertEqual(self.build(report, issue)[1], [])

    def test_a_tried_and_failed_reproduction_closes_the_issue(self):
        for ending in ("BLOCKED cannot reproduce", "BLOCKED cannot reproduce."):
            with self.subTest(ending=ending):
                closed = self.build(TRIED + ending)[1]
                self.assertEqual(len(closed), 1)
                self.assertIn("not planned", closed[0])
                self.assertIn("Action: Press Save", closed[0][-1])

    def test_the_builder_is_told_both_endings(self):
        text = (ROOT / "chain/prompts/build.md").read_text()
        self.assertIn("`BLOCKED cannot run here: <what is missing>`", text)
        self.assertIn("`BLOCKED cannot reproduce`", text)

    def test_attempt_template_matches_report_contract(self):
        text = (ROOT / "chain/prompts/build.md").read_text()
        template = next(line.strip() for line in text.splitlines() if "Attempt: Step <number>" in line)
        report = ("## Checks run\n" + template.replace("<number>", "1").replace(
            "<exact step text>", "Press Save at 390px") + "\n\n## Not done\nnone\n\nBLOCKED cannot reproduce")
        self.assertIn("`Result: reproduced`", text)
        self.assertEqual(len(self.build(report)[1]), 1)



    def test_wrapped_issue_step_requires_its_continuation(self):
        issue = "## Steps to reproduce\n1. Open settings and edit the notification value.\n   Save it at 390px.\n"
        partial = ("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Open settings and edit the notification value. | "
                   "Result: not reproduced\n\n## Not done\nnone\n\nBLOCKED cannot reproduce")
        complete = ("## Checks run\nAttempt: Step 1 | Ran: yes | Action: Open settings and edit the notification value. Save it at 390px. | "
                    "Result: not reproduced\n\n## Not done\nnone\n\nBLOCKED cannot reproduce")
        self.assertEqual(self.build(partial, issue)[1], [])
        self.assertEqual(len(self.build(complete, issue)[1]), 1)


if __name__ == "__main__":
    unittest.main()
