"""#934: board limits stay isolated when the upgrade test loads the board first."""

import subprocess
import sys
import unittest
from pathlib import Path


class TestBoardTestOrder(unittest.TestCase):
    def test_upgrades_then_board_limits_uses_the_limits_test_work_folder(self):
        root = Path(__file__).resolve().parents[2]
        tests = root / "chain" / "tests"
        chain = root / "chain"
        script = (
            "import sys\n"
            f"sys.path[:0] = [{str(tests)!r}, {str(chain)!r}, {str(root)!r}]\n"
            "import test_board_upgrades\n"
            "import test_issue_353_board_limits\n"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", script], cwd=root, capture_output=True, text=True, check=False, timeout=45
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)


if __name__ == "__main__":
    unittest.main()
