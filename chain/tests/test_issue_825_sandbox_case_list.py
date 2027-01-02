"""#825: every detected sandbox test file must be in the recovery run list."""

import importlib.util
import re
import unittest
from pathlib import Path
from unittest.mock import patch

GUARD_PATH = Path(__file__).with_name("test_issue_825_sandbox_tests_in_ci.py")
SPEC = importlib.util.spec_from_file_location("sandbox_tests_in_ci", GUARD_PATH)
GUARD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GUARD)


class SandboxCaseListTest(unittest.TestCase):
    def test_omitting_profile_file_from_run_list_is_detected(self):
        workflow_path = GUARD.ROOT / ".github/workflows/ci.yml"
        original_read_text = Path.read_text

        def read_text(path, *args, **kwargs):
            text = original_read_text(path, *args, **kwargs)
            if path.resolve() == workflow_path.resolve():
                return re.sub(r"(?m)^          test_sandbox_profiles\n", "", text, count=1)
            return text

        with patch.object(Path, "read_text", read_text), self.assertRaises(AssertionError):
            GUARD.SandboxTestsInCI().test_the_job_with_the_sandbox_runs_every_file_that_needs_it()


if __name__ == "__main__":
    unittest.main()
