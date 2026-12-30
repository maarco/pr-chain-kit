"""Regression coverage for nested paths in README.md's layout block."""
import fixture_config  # noqa: F401,I001

import unittest
from pathlib import Path
from unittest.mock import patch

import test_issue_573_readme_claims as readme_claims


class NestedLayoutPaths(unittest.TestCase):
    def test_layout_guard_rejects_a_missing_documented_child_path(self):
        missing = readme_claims.ROOT / "docs/RUNNERS.md"
        real_exists = Path.exists

        def exists_with_missing_child(path):
            if path == missing:
                return False
            return real_exists(path)

        with patch.object(Path, "exists", exists_with_missing_child):
            result = unittest.TestResult()
            readme_claims.ReadmeClaims(
                "test_the_layout_lists_real_paths_and_every_folder"
            ).run(result)

        self.assertFalse(result.wasSuccessful(), "missing nested path must fail the layout guard")
        self.assertEqual(len(result.failures), 1)
        self.assertIn("docs/RUNNERS.md", result.failures[0][1])


if __name__ == "__main__":
    unittest.main()
