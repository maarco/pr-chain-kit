"""#728: loading the place-log tests must not capture another test's config."""

import subprocess
import sys
import unittest
from pathlib import Path


class PlaceLogTestIsolation(unittest.TestCase):
    def test_loading_exclusion_tests_does_not_replace_remote_resume_function(self):
        root = Path(__file__).resolve().parents[2]
        tests = root / "chain" / "tests"
        chain = root / "chain"
        script = (
            "import sys\n"
            f"sys.path[:0] = [{str(tests)!r}, {str(chain)!r}]\n"
            "import shared_steps\n"
            "original = shared_steps.remote_resume_candidates\n"
            "import test_issue_390_resume_excluded\n"
            "assert shared_steps.remote_resume_candidates is original\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script], cwd=root, capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_loading_place_log_tests_does_not_capture_later_work_directory(self):
        root = Path(__file__).resolve().parents[2]
        tests = root / "chain" / "tests"
        chain = root / "chain"
        script = (
            "import sys\n"
            f"sys.path[:0] = [{str(tests)!r}, {str(chain)!r}]\n"
            "import test_issue_728_place_log\n"
            "import test_issue_481_resume_concurrency as resume\n"
            "assert resume.pc.WORK == resume.WORK, (resume.pc.WORK, resume.WORK)\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script], cwd=root, capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)


if __name__ == "__main__":
    unittest.main()
