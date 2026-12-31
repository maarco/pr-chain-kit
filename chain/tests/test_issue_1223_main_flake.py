"""Main-flake detection covers aggregate checks, browser checks, and rerun attempts."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def completed(returncode=0, stdout="", stderr=""):
    return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class MainFlakeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="issue1223-")
        self.addCleanup(self.tmp.cleanup)
        self.old_env = {key: os.environ.get(key) for key in
                        ("PR_CHAIN_CONFIG", "KIT_PYTHON", "KIT_WORK", "PR_CHAIN_WT_ROOT")}
        self.addCleanup(self.restore_env)
        root = Path(self.tmp.name)
        os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_PYTHON=sys.executable,
                          KIT_WORK=str(root / "work"), PR_CHAIN_WT_ROOT=str(root / "wt"))
        loader = importlib.machinery.SourceFileLoader("pc1223", str(ROOT / "bin/pr-chain"))
        pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("pc1223", loader))
        loader.exec_module(pc)
        pc.DRY = False
        pc.ledger = lambda **_kwargs: None
        self.pc = pc

    def restore_env(self):
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    @staticmethod
    def check(job_id="99"):
        return {"name": "ci/tests", "detailsUrl":
                f"https://github.com/o/r/actions/runs/52848605280/job/{job_id}"}

    def test_aggregate_check_reads_run_when_its_job_log_has_no_test_name(self):
        job_log = "\n".join(f"aggregate output {line}" for line in range(79))
        run_log = "tests\tTests\t2026-12-30T10:00:00Z FAILED chain/tests/test_flaky.py::test_case - failed\n"
        calls = []

        def fake_sh(*args, **_kwargs):
            calls.append(args)
            if args[:3] == ("gh", "run", "view"):
                return completed(stdout=job_log if "--job" in args else run_log)
            return completed(97, stderr=f"unexpected command: {args}")

        self.pc.sh = fake_sh
        self.pc.main_failed_tests = lambda: {"chain/tests/test_flaky.py::test_case"}
        reruns = []
        self.pc.ci_rerun = lambda *_args, **_kwargs: (reruns.append(True), True)[1]
        self.pc.ci_red = lambda *_args: []

        self.assertTrue(self.pc.main_flake_rerun(1223, "a" * 40, [self.check()]))
        self.assertEqual(reruns, [True])
        self.assertTrue(any("--job" in call for call in calls))
        self.assertTrue(any("--log-failed" in call and "--job" not in call for call in calls))

    def test_browser_check_failure_line_is_a_test_id(self):
        browser_log = "tests\tBrowser\t2026-12-30T10:00:00Z FAIL home-provider-3353 (283.1s) <run-folder>\n"
        self.pc.sh = lambda *args, **_kwargs: completed(stdout=browser_log)
        self.pc.main_failed_tests = lambda: {"home-provider-3353"}
        reruns = []
        self.pc.ci_rerun = lambda *_args, **_kwargs: (reruns.append(True), True)[1]
        self.pc.ci_red = lambda *_args: []

        self.assertTrue(self.pc.main_flake_rerun(1223, "b" * 40, [self.check()]))
        self.assertEqual(reruns, [True])

    def test_failed_first_attempt_counts_after_main_rerun_passes(self):
        self.pc.gh_json = lambda *_args: [{"databaseId": 42, "conclusion": "success", "attempt": 2}]
        attempts = []

        def fake_sh(*args, **_kwargs):
            if args[:3] == ("gh", "run", "view") and "--attempt" in args:
                attempt = args[args.index("--attempt") + 1]
                attempts.append(attempt)
                if attempt == "1":
                    return completed(stdout="FAILED chain/tests/test_flaky.py::test_case - failed\n")
                return completed(stdout="")
            return completed(97, stderr=f"unexpected command: {args}")

        self.pc.sh = fake_sh

        self.assertEqual(self.pc.main_failed_tests(), {"chain/tests/test_flaky.py::test_case"})
        self.assertEqual(attempts, ["1", "2"])

    def test_test_not_seen_on_main_is_left_for_fixer(self):
        run_log = "tests\tTests\t2026-12-30T10:00:00Z FAILED chain/tests/test_new.py::test_regression - failed\n"
        self.pc.sh = lambda *_args, **_kwargs: completed(stdout=run_log)
        self.pc.main_failed_tests = lambda: {"chain/tests/test_old.py::test_flaky"}
        reruns = []
        self.pc.ci_rerun = lambda *_args, **_kwargs: (reruns.append(True), True)[1]

        self.assertFalse(self.pc.main_flake_rerun(1223, "c" * 40, [self.check()]))
        self.assertEqual(reruns, [])


if __name__ == "__main__":
    raise SystemExit(unittest.main())
