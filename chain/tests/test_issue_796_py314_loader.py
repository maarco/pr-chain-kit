"""Issue 796's worker refusal regression must run on the supported Python 3.14 CI job."""
import subprocess
import sys
import unittest
from pathlib import Path


class Issue796LoaderTest(unittest.TestCase):
    def test_worker_refusal_regression_module_runs(self):
        target = Path(__file__).with_name("test_issue_796_worker_refusal_guidance.py")
        result = subprocess.run([sys.executable, "-B", str(target)], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)


if __name__ == "__main__":
    unittest.main()
