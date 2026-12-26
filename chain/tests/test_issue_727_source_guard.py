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

    def test_nested_fallback_timeout_and_deadline_literals_are_reported(self):
        source = (
            "def fetch(timeout=None):\n"
            "    run(timeout=timeout or 30)\n"
            "def wait_for_result(timeout=None):\n"
            "    deadline = time.monotonic() + (timeout or 120)\n"
        )
        found = scan(source)
        self.assertIn((2, "timeout=30"), found)
        self.assertIn((4, "deadline addend=120"), found)


if __name__ == "__main__":
    unittest.main()
