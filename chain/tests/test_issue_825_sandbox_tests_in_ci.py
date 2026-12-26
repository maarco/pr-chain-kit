"""Every test file that needs Bubblewrap runs in the one CI job that has it; elsewhere its tests are skipped (#825)."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NEEDS_SANDBOX = re.compile(
    r"""(?:^[ \t]*@unittest\.skipUnless\(.*which\("bwrap"\)|^[ \t]*if bwrap_probe_available:)""",
    re.MULTILINE,
)


class SandboxTestsInCI(unittest.TestCase):
    def test_the_job_with_the_sandbox_runs_every_file_that_needs_it(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        job = re.search(r"\n  recovery:\n(.*?)\n  \w[\w-]*:\n", workflow, re.DOTALL).group(1)
        self.assertIn("bubblewrap", job)
        needs = [path.stem for path in sorted((ROOT / "chain/tests").glob("test_*.py"))
                 if path != Path(__file__).resolve() and NEEDS_SANDBOX.search(path.read_text())]
        self.assertIn("test_shared_cli_build", needs)
        self.assertIn("test_sandbox_profiles", needs)
        case_list = re.search(r'(?ms)^[ \t]+cases="\n(.*?)"[ \t]*(?=\n)', job)
        self.assertIsNotNone(case_list, "recovery job has no sandbox case list")
        case_files = {case.split(":", 1)[0] for case in case_list.group(1).split()}
        self.assertEqual(set(needs), case_files)

    def test_sandbox_cases_run_serially_in_separate_processes(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        job = re.search(r"\n  recovery:\n(.*?)\n  \w[\w-]*:\n", workflow, re.DOTALL).group(1)
        cases = (
            "test_crashed_builder_resumes_on_another_controller_and_opens_one_draft",
            "test_failed_preflight_parks_shared_retry_without_building",
            "test_preflight_closes_resolved_issue_before_starting_builder",
            "test_registry_outage_and_cli_restart_reset_stale_observation_interval",
        )
        for case in cases:
            with self.subTest(case=case):
                self.assertIn(case, job)
        self.assertIn("for case_id in $cases; do", job)
        self.assertIn('"chain/tests/$file.py" -v -k "$test_name"', job)

    def test_recovery_rejects_unexpected_skips_but_allows_docker_image_skip(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        job = re.search(r"\n  recovery:\n(.*?)\n  \w[\w-]*:\n", workflow, re.DOTALL).group(1)
        self.assertRegex(job, r'(?m)^\s*skipped=.*grep -v "shared worker image".*$')
        self.assertRegex(job, r'(?m)^\s*if .*\[ -n "\$skipped" \].*; then$')


if __name__ == "__main__":
    unittest.main()
