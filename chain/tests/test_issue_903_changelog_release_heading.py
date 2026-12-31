"""A release heading inserted after Unreleased is not an Unreleased addition."""
import ast
import difflib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "agent-kit/land/changelog_merge.py"

def load_changelog_functions():
    tree = ast.parse(SOURCE.read_text())
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                 and node.name in {"section_bounds", "pr_additions"}]
    namespace = {"difflib": difflib}
    module = ast.Module(body=functions, type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(SOURCE), "exec"), namespace)  # noqa: S102
    return namespace


class ChangelogReleaseHeading(unittest.TestCase):
    def setUp(self):
        self.functions = load_changelog_functions()
        self.base = ["# Changelog\n", "\n", "## [Unreleased]\n", "\n", "### Fixed\n", "- kept\n",
                     "\n", "## [1.0]\n"]

    def test_new_release_heading_after_unreleased_requires_hand_resolve(self):
        pr = self.base[:7] + ["## [1.1]\n", "\n"] + self.base[7:]

        self.assertIsNone(self.functions["pr_additions"](self.base, pr))

    def test_level_two_heading_with_markdown_whitespace_requires_hand_resolve(self):
        for release_heading in ("##\t[1.1]\n", "   ## [1.1]\n"):
            with self.subTest(release_heading=release_heading):
                pr = self.base[:7] + [release_heading, "\n"] + self.base[7:]

                self.assertIsNone(self.functions["pr_additions"](self.base, pr))

    def test_unreleased_bullet_is_still_accepted(self):
        pr = self.base[:6] + ["- new fix\n"] + self.base[6:]

        self.assertEqual(self.functions["pr_additions"](self.base, pr),
                         [("### Fixed\n", ["- new fix\n"])])


if __name__ == "__main__":
    unittest.main()
