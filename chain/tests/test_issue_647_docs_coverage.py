"""Runtime saved-state fields must not become config documentation requirements."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import runpy
import unittest


ROOT = Path(__file__).resolve().parents[2]


class DocsCoverageRegressionTest(unittest.TestCase):
    def test_runtime_state_fields_are_not_config_keys(self):
        output = StringIO()
        with redirect_stdout(output):
            with self.assertRaises(SystemExit) as result:
                runpy.run_path(str(ROOT / "chain/tests/test_docs_coverage.py"))
        self.assertEqual(result.exception.code, 0, output.getvalue())


if __name__ == "__main__":
    unittest.main()
