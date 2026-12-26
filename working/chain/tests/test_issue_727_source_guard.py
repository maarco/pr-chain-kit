"""The hardcoded-value guard catches deadline arithmetic and zero-valued limits."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain" / "tests"))
from test_issue_727_tuning import scan  # noqa: E402


class SourceGuard(unittest.TestCase):
    def test_deadline_addend_is_reported(self):
        source = "def wait_for_result():\n    deadline = time.monotonic() + 120\n"
        self.assertIn((2, "deadline addend=120"), scan(source))

    def test_zero_valued_cap_is_reported(self):
        self.assertIn((1, "TRANSIENT_CAP=0"), scan("TRANSIENT_CAP = 0\n"))


if __name__ == "__main__":
    unittest.main()
