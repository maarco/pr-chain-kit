"""Evidence validation for independent issue reproduction checks."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import issue_reproduction


class VerificationEvidence(unittest.TestCase):
    def test_accepts_pinned_complete_flake_evidence(self):
        evidence = {"result": "REPRODUCED", "commit": "a" * 40,
                    "command": "pytest test_flaky.py", "runs": 20,
                    "passed": 19, "failed": 1, "output": "one assertion failed"}
        result = issue_reproduction.validate(evidence, "a" * 40, 20, test_named=True)
        self.assertEqual(result["result"], "REPRODUCED")

    def test_incomplete_or_unpinned_evidence_is_inconclusive(self):
        base = {"result": "NOT REPRODUCED", "commit": "a" * 40,
                "command": "pytest test_flaky.py", "runs": 20,
                "passed": 20, "failed": 0, "output": "20 passed"}
        for change in ({"commit": "b" * 40}, {"runs": 1, "passed": 1},
                       {"passed": 19}, {"command": ""}, {"output": ""},
                       {"failed": True}):
            with self.subTest(change=change):
                self.assertEqual(issue_reproduction.validate(base | change, "a" * 40, 20, test_named=True)["result"], "INCONCLUSIVE")

    def test_failed_runs_cannot_support_not_reproduced(self):
        evidence = {"result": "NOT REPRODUCED", "commit": "a" * 40,
                    "command": "pytest test_flaky.py", "runs": 20,
                    "passed": 19, "failed": 1, "output": "one failure"}
        self.assertEqual(issue_reproduction.validate(evidence, "a" * 40, 20, test_named=True)["result"], "INCONCLUSIVE")


class ControllerObservedRuns(unittest.TestCase):
    def test_counts_are_derived_from_runner_and_not_report(self):
        calls = []
        def run(argv):
            calls.append(argv)
            return (0, '1 passed') if len(calls) < 3 else (1, '1 failed')
        result = issue_reproduction.observe_runs(['pytest', 'test_example.py'], 3, run)
        self.assertEqual((result['runs'], result['passed'], result['failed']), (3, 2, 1))
        self.assertEqual(len(calls), 3)

    def test_unavailable_output_or_sensitive_data_is_inconclusive(self):
        for output in ('', 'token=abcdabcdabcdabcd'):
            with self.subTest(output=output):
                result = issue_reproduction.observe_runs(['pytest', 'test_example.py'], 2,
                    lambda argv, output=output: (0, output))
                self.assertEqual(result['result'], 'INCONCLUSIVE')

    def test_shell_and_empty_arguments_are_rejected(self):
        for argv in ([], ['sh', '-c', 'true'], ['pytest', 'a; b'], ['pytest', '']):
            with self.subTest(argv=argv):
                self.assertEqual(issue_reproduction.observe_runs(argv, 2, lambda argv: (0, 'ok'))['result'], 'INCONCLUSIVE')


class PytestTargetEvidence(unittest.TestCase):
    def test_command_must_name_actual_issue_target(self):
        issue = 'Run tests/test_flaky.py::test_case'
        self.assertTrue(issue_reproduction.valid_pytest_command(['pytest', 'tests/test_flaky.py::test_case', '-q'], issue))
        for argv in (['echo', 'tests/test_flaky.py::test_case'],
                     ['pytest', 'tests/test_flaky.py::test_case', '--collect-only'],
                     ['pytest', 'tests/test_other.py'],
                     ['pytest', 'tests/test_flaky.py']):
            with self.subTest(argv=argv):
                self.assertFalse(issue_reproduction.valid_pytest_command(argv, issue))

    def test_zero_collection_is_inconclusive(self):
        result = issue_reproduction.observe_runs(['pytest', 'test_example.py'], 2,
                                                  lambda argv: (0, 'no tests ran in 0.01s'))
        self.assertEqual(result['result'], 'INCONCLUSIVE')


class RealPytestRuns(unittest.TestCase):
    def test_actual_passing_and_empty_pytest_sessions(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory(prefix="issue-452-real-tests-") as tmp:
            root = Path(tmp)
            (root / "test_fixture.py").write_text("def test_example():\n    assert True\n")
            (root / "test_empty.py").write_text("# no tests\n")
            (root / "test_red.py").write_text("def test_example():\n    assert False\n")
            env = {"HOME": tmp, "PATH": os.environ.get("PATH", ""),
                   "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONDONTWRITEBYTECODE": "1"}
            def run(argv):
                return issue_reproduction.run_bounded(argv, root, env, timeout=20)
            observed = issue_reproduction.observe_runs(
                [sys.executable, "-m", "pytest", "test_fixture.py", "-q"], 2, run)
            self.assertEqual((observed["runs"], observed["passed"], observed["failed"]), (2, 2, 0))
            failed = issue_reproduction.observe_runs(
                [sys.executable, "-m", "pytest", "test_red.py", "-q"], 2, run)
            self.assertEqual((failed["runs"], failed["passed"], failed["failed"]), (2, 0, 2))
            empty = issue_reproduction.observe_runs(
                [sys.executable, "-m", "pytest", "test_empty.py", "-q"], 1, run)
            self.assertEqual(empty["result"], "INCONCLUSIVE")


class BoundedProcess(unittest.TestCase):
    def test_output_limit_and_timeout_fail_closed(self):
        with self.assertRaises(ValueError):
            issue_reproduction.run_bounded([sys.executable, "-c", "print('x' * 30000)"], None, {}, timeout=5)
        with self.assertRaises(TimeoutError):
            issue_reproduction.run_bounded([sys.executable, "-c", "import time; time.sleep(5)"], None, {}, timeout=0.1)


class VerificationConfig(unittest.TestCase):
    def test_runs_and_closure_are_validated(self):
        import json

        import shared_config
        workflow = json.loads((Path(__file__).resolve().parents[2] / "docs/specs/github-coordination/proposed/workflow.json").read_text())
        options = workflow["nodes"]["shared_build"]["settings"]["reproduction"]
        shared_config.validate_workflow(workflow)
        for bad in ({"test_runs": 0}, {"test_runs": True}, {"test_runs": 101},
                    {"close_if_not_reproduced": "true"}, {"unknown": True}):
            with self.subTest(bad=bad):
                workflow["nodes"]["shared_build"]["settings"]["reproduction"] = bad
                with self.assertRaises(ValueError):
                    shared_config.validate_workflow(workflow)
        workflow["nodes"]["shared_build"]["settings"]["reproduction"] = options


if __name__ == "__main__":
    unittest.main()
