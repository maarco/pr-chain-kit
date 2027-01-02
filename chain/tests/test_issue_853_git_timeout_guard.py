"""Keep the one-second Git timeout tests sensitive to slower-than-configured runs."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
TEST_FILE = ROOT / "chain" / "tests" / "test_issue_524_shared_git_timeout.py"
SPEC = importlib.util.spec_from_file_location("issue_524_timeout_test", TEST_FILE)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_checked_timeout_rejects_an_eleven_second_elapsed_time() -> None:
    case = unittest.TestCase()
    with mock.patch.object(MODULE.time, "monotonic", lambda: 11.0):
        with case.assertRaisesRegex(AssertionError, "not less than 10"):
            MODULE._assert_timeout_returns_promptly(case, 0.0)


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-q"]))
