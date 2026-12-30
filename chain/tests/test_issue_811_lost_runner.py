"""Lost self-hosted runners get one failed-job rerun, then keep the existing CI routing."""
import importlib
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
fixture_config = importlib.import_module("fixture_config")
chain_steps = importlib.import_module("chain_steps")

HEAD = "a" * 40
BAD = {"name": "ci/tests", "conclusion": "FAILURE",
       "detailsUrl": "https://github.com/example/repo/actions/runs/811/job/22"}
FOREIGN = ["tests (macos-latest, 3.14) (macOS)"]
LOST = "tests (macos-latest, 3.14) (macOS)"


class LostRunner(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=self.temp.name,
                          PR_CHAIN_WT_ROOT=str(Path(self.temp.name) / "wt"))
        loader = importlib.machinery.SourceFileLoader("issue811lostrunner", str(ROOT / "bin/pr-chain"))
        self.pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(self.pc)
        self.pc.DRY = False
        self.pc.CHECKS = ("ci/tests",)
        self.pc.DRIFT_TRIES = 3
        self.pc.FoldResource = type("FoldResource", (Exception,), {})
        self.pc.FoldRed = type("FoldRed", (Exception,), {})
        self.pc.pr_info = lambda *_args, **_kwargs: {}
        self.pc.branch_head = lambda _info: HEAD
        self.pc.foreign_platform_ci_failures = lambda _bad: FOREIGN
        self.pc.foreign_ci_hold = lambda *_args: False
        self.pc.main_flake_rerun = lambda *_args: False
        self.pc.ledger_rows = []
        self.pc.ledger = lambda **row: self.pc.ledger_rows.append(row)
        self.pc.log = lambda *_args: None
        self.finding_calls = []
        self.pc.ci_findings = lambda *_args, **_kwargs: (
            self.finding_calls.append(_args) or Path(self.temp.name) / "ci.md"
        )
        self.ctx = types.SimpleNamespace(pc=self.pc, pr=811, counts={"rounds": 1}, head=None)

    def run_ci_red(self, checks, lost, should_rerun=True):
        reads = iter(checks)
        self.pc.ci_red = lambda _pr, _head: next(reads, [])
        lost_reads = iter(lost)
        self.pc.lost_runner_ci_failures = lambda _bad: next(lost_reads, [])
        calls = []

        def perform_rerun(pr, head, bad, *, why):
            calls.append((pr, head, bad, why))
            return should_rerun

        self.pc.ci_rerun = perform_rerun

        def fold(ctx):
            ctx.head = HEAD
            return "clean"

        with mock.patch.object(chain_steps, "_fold_red_ci_main", side_effect=fold):
            result = chain_steps.ci_red(self.ctx, {})
        return result, calls

    def test_lost_runner_reruns_failed_required_jobs_once(self):
        result, calls = self.run_ci_red([[BAD], []], [[LOST]])

        self.assertEqual(result, "not_red")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:3], (811, HEAD, [BAD]))
        self.assertIn("lost communication", calls[0][3].lower())
        self.assertIn(LOST, calls[0][3])

    def test_second_lost_run_is_parked_and_names_runner_in_ledger(self):
        result, calls = self.run_ci_red([[BAD], [BAD]], [[LOST], [LOST]])

        self.assertEqual(result, "platform_hold")
        self.assertEqual(len(calls), 1)
        self.assertIn("lost communication", self.ctx.why.lower())
        self.assertIn(LOST, self.ctx.why)
        hold = next(row for row in self.pc.ledger_rows if row.get("stage") == "ci-platform-hold")
        self.assertIn(LOST, hold["why"])

    def test_readable_test_failure_after_retry_keeps_fixer_route(self):
        result, _calls = self.run_ci_red([[BAD], [BAD]], [[LOST], []])
        self.assertEqual(result, "red")
        self.assertEqual(len(self.finding_calls), 1)

    def test_annotation_helper_requires_all_failed_jobs_to_show_runner_loss(self):
        helper = getattr(self.pc, "lost_runner_ci_failures", None)
        self.assertTrue(callable(helper), "lost-runner annotation evidence helper is missing")
        run_url = "https://github.com/example/repo/actions/runs/811"
        job = {"id": 22, "name": "tests (macos-latest, 3.14)", "conclusion": "failure",
               "labels": ["macos-latest"],
               "check_run_url": "https://api.github.com/repos/example/repo/check-runs/220"}
        summary = {"id": 23, "name": "ci/tests", "conclusion": "failure",
                   "steps": [{"name": "Fail unless every required test job passed", "conclusion": "failure"}]}
        answers = {
            "repos/example/repo/actions/runs/811/jobs?per_page=100": {"jobs": [job, summary]},
            "repos/example/repo/check-runs/220/annotations?per_page=100": [
                {"message": "The self-hosted runner lost communication with the server."}],
        }
        self.pc.REPO = "example/repo"
        self.pc.gh_json = lambda _api, path: answers[path]

        self.assertEqual(helper([{"name": "ci/tests", "detailsUrl": run_url}]), [LOST])

        failing_linux = {"id": 24, "name": "tests (ubuntu-latest, 3.14)", "conclusion": "failure",
                         "labels": ["ubuntu-latest"],
                         "check_run_url": "https://api.github.com/repos/example/repo/check-runs/240"}
        answers["repos/example/repo/actions/runs/811/jobs?per_page=100"] = {"jobs": [job, failing_linux, summary]}
        answers["repos/example/repo/check-runs/240/annotations?per_page=100"] = []
        self.assertEqual(helper([{"name": "ci/tests", "detailsUrl": run_url}]), [])

    def test_annotation_helper_ignores_current_ci_summary_step(self):
        job = {"id": 22, "name": "tests (macos-latest, 3.14)", "conclusion": "failure",
               "labels": ["self-hosted", "macOS", "ARM64"],
               "check_run_url": "https://api.github.com/repos/example/repo/check-runs/220"}
        summary = {"id": 23, "name": "ci/tests", "conclusion": "failure",
                   "steps": [{"name": "Require CI jobs to pass", "conclusion": "failure"}],
                   "check_run_url": "https://api.github.com/repos/example/repo/check-runs/230"}
        run_url = "https://github.com/example/repo/actions/runs/811"
        answers = {
            "repos/example/repo/actions/runs/811/jobs?per_page=100": {"jobs": [job, summary]},
            "repos/example/repo/check-runs/220/annotations?per_page=100": [
                {"message": "The self-hosted runner lost communication with the server."}],
            "repos/example/repo/check-runs/230/annotations?per_page=100": [],
        }
        self.pc.REPO = "example/repo"
        self.pc.gh_json = lambda _api, path: answers[path]

        self.assertEqual(self.pc.lost_runner_ci_failures([{"name": "ci/tests", "detailsUrl": run_url}]), [LOST])

    def test_batch_runner_diagnosis_ignores_current_ci_summary_step(self):
        run_url = "https://github.com/example/repo/actions/runs/811"
        jobs = [
            {"id": 23, "name": "ci/tests", "conclusion": "failure",
             "steps": [{"name": "Require CI jobs to pass", "conclusion": "failure"}]},
            {"id": 22, "name": "tests (macos-latest, 3.14)", "conclusion": "cancelled",
             "runner_id": 0, "runner_name": "", "labels": ["macos-latest"], "steps": []},
        ]
        self.pc.REPO = "example/repo"
        self.pc.gh_json = lambda _api, path: (
            {"jobs": jobs} if path.endswith("/actions/runs/811/jobs?per_page=100")
            else {"run_attempt": 1, "status": "completed"}
        )

        diagnosis = self.pc.batch_runner_diagnosis(
            ["ci/tests"], [{"name": "ci/tests", "conclusion": "FAILURE", "detailsUrl": run_url}]
        )

        self.assertIsNotNone(diagnosis)
        self.assertEqual(diagnosis["jobs"][0]["name"], "tests (macos-latest, 3.14)")

    def test_annotation_helper_reads_later_pages(self):
        job = {"id": 22, "name": "tests (macos-latest, 3.14)", "conclusion": "failure",
               "labels": ["macos-latest"],
               "check_run_url": "https://api.github.com/repos/example/repo/check-runs/220"}
        run_url = "https://github.com/example/repo/actions/runs/811"
        first_page = "repos/example/repo/check-runs/220/annotations?per_page=100"
        second_page = first_page + "&page=2"
        answers = {
            "repos/example/repo/actions/runs/811/jobs?per_page=100": {"jobs": [job], "total_count": 1},
            first_page: [{"message": "unrelated annotation"}] * 100,
            second_page: [{"message": "The self-hosted runner lost communication with the server."}],
        }
        calls = []
        self.pc.REPO = "example/repo"

        def gh_json(_api, path):
            calls.append(path)
            return answers[path]

        self.pc.gh_json = gh_json
        result = self.pc.lost_runner_ci_failures([{"name": "ci/tests", "detailsUrl": run_url}])

        self.assertEqual(result, [LOST])
        self.assertIn(second_page, calls)

    def test_ci_rerun_records_reason_in_ledger(self):
        why = "required CI rerun: self-hosted runner lost communication with the server: " + LOST
        logs = []
        self.pc.sh = lambda *_args, **_kwargs: types.SimpleNamespace(returncode=0, stdout="", stderr="")
        self.pc.gh_json = lambda *_args, **_kwargs: {"status": "completed", "conclusion": "failure"}
        self.pc.wait_ci = lambda *_args: "GREEN"
        self.pc.log = logs.append

        with mock.patch.object(self.pc.time, "sleep", return_value=None):
            self.assertTrue(self.pc.ci_rerun(811, HEAD, [BAD], why=why))

        rerun = next(row for row in self.pc.ledger_rows if row.get("stage") == "ci-rerun")
        self.assertEqual(rerun["why"], why)
        self.assertTrue(any(why in message for message in logs))


if __name__ == "__main__":
    unittest.main()
