"""A completed failed job's log is readable while another job in its run is still open."""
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
STILL_RUNNING = "run 456 is still in progress; logs will be available when it is complete"


def completed(returncode=0, stdout="", stderr=""):
    return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class OpenRunLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="issue1016-")
        self.addCleanup(self.tmp.cleanup)
        self.old_env = {key: os.environ.get(key) for key in
                        ("PR_CHAIN_CONFIG", "KIT_PYTHON", "KIT_WORK", "PR_CHAIN_WT_ROOT")}
        self.addCleanup(self.restore_env)
        root = Path(self.tmp.name)
        os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_PYTHON=sys.executable,
                          KIT_WORK=str(root / "work"), PR_CHAIN_WT_ROOT=str(root / "wt"))
        loader = importlib.machinery.SourceFileLoader("pc1016", str(ROOT / "bin/pr-chain"))
        pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("pc1016", loader))
        loader.exec_module(pc)
        pc.DRY = False
        self.pc = pc

    def restore_env(self):
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def stub_open_run(self, logs, api_error=None):
        calls, api_reads = [], []

        def fake_sh(*args, **kwargs):
            calls.append(args)
            if args[:3] == ("gh", "run", "view"):
                return completed(1, stderr=STILL_RUNNING)
            if args[:2] == ("gh", "api"):
                endpoint = next(arg for arg in args[2:] if arg.startswith("repos/"))
                api_reads.append(endpoint)
                if api_error is not None:
                    return completed(1, stderr=api_error)
                job_id = endpoint.rsplit("/", 2)[-2]
                return completed(stdout=logs[job_id])
            return completed(97, stderr=f"unexpected command: {args}")

        self.pc.sh = fake_sh
        return calls, api_reads

    @staticmethod
    def check(job_id):
        return {"name": "ci/tests", "detailsUrl":
                f"https://github.com/o/r/actions/runs/456/job/{job_id}"}

    def test_findings_fall_back_to_direct_logs_once_per_red_job(self):
        calls, api_reads = self.stub_open_run({
            "789": "2026-12-27T04:20:57Z FAIL chain/tests/test_x.py\n",
            "790": "2026-12-27T04:20:58Z FAIL chain/tests/test_y.py\n",
        })
        finding = self.pc.ci_findings(1016, 1, "a" * 40, [self.check("789"), self.check("790")]).read_text()
        self.assertIn("FAIL chain/tests/test_x.py", finding)
        self.assertIn("FAIL chain/tests/test_y.py", finding)
        self.assertEqual(api_reads, [
            f"repos/{self.pc.REPO}/actions/jobs/789/logs",
            f"repos/{self.pc.REPO}/actions/jobs/790/logs",
        ])
        self.assertEqual(sum("--log-failed" in call for call in calls), 4)

    def test_finished_run_keeps_the_existing_log_path(self):
        calls = []

        def fake_sh(*args, **kwargs):
            calls.append(args)
            return completed(stdout=(
                "ci/tests\tRun tests\t2026-12-27T04:20:57Z FAIL chain/tests/test_x.py\n"))

        self.pc.sh = fake_sh
        finding = self.pc.ci_findings(1016, 1, "a" * 40, [self.check("789")]).read_text()
        self.assertIn("FAIL chain/tests/test_x.py", finding)
        self.assertEqual(len(calls), 1)
        self.assertIn("--log-failed", calls[0])

    def test_other_job_log_readers_use_the_direct_log(self):
        log = ("2026-12-27T04:20:57Z Traceback (most recent call last):\n"
               "2026-12-27T04:20:58Z FAILED chain/tests/test_x.py::test_case\n")
        _calls, api_reads = self.stub_open_run({"789": log})
        check = self.check("789")
        self.assertFalse(self.pc.foreign_ci_hold(1016, "a" * 40, [check], ["tests (macOS)"]))
        self.assertEqual(self.pc.failed_test_ids([check]), {"chain/tests/test_x.py::test_case"})
        self.pc.main_failed_tests = lambda: {"chain/tests/test_x.py::test_case"}
        self.pc.ledger = lambda **_kwargs: None
        self.pc.ci_rerun = lambda *_args, **_kwargs: True
        self.pc.ci_red = lambda *_args: []
        self.assertTrue(self.pc.main_flake_rerun(1016, "a" * 40, [check]))
        _step, lines = self.pc.ci_check_log(check)
        self.assertTrue(any("FAILED chain/tests/test_x.py::test_case" in line for line in lines))
        self.assertEqual(len(api_reads), 4)

    def test_unreadable_log_names_the_reason_in_one_line(self):
        _calls, _api_reads = self.stub_open_run({}, api_error="HTTP 403: direct log access denied")
        finding = self.pc.ci_findings(1016, 1, "a" * 40, [self.check("789")]).read_text()
        unavailable = [line for line in finding.splitlines() if "Log unavailable:" in line]
        self.assertEqual(len(unavailable), 1)
        self.assertIn("HTTP 403: direct log access denied", unavailable[0])

    def test_direct_log_secrets_are_redacted(self):
        secret = "ghp_" + "A" * 36
        log = f"2026-12-27T04:20:57Z FAIL chain/tests/test_x.py token={secret}\n"
        self.stub_open_run({"789": log})
        finding = self.pc.ci_findings(1016, 1, "a" * 40, [self.check("789")]).read_text()
        self.assertNotIn(secret, finding)
        self.assertIn("[redacted]", finding)


if __name__ == "__main__":
    unittest.main()
