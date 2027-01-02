"""No agent text asks for a complete test suite, and the shared guide forbids one (#1326)."""
import fixture_config  # noqa: F401,I001
import re
import unittest
from pathlib import Path

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"
# A test command in backticks that names no file, folder, placeholder or test name, so it runs everything.
COMPLETE = re.compile(r"`(?:npx vitest(?: run)?|npm (?:run )?test|(?:[\w./{}]+ -m )?pytest)(?: --?[\w:=-]+)*`")
PIPED_COMPLETE = re.compile(
    r"`(?:npx vitest(?: run)?|npm (?:run )?test|(?:[\w./{}]+ -m )?pytest)"
    r"(?: --?[\w:=-]+)*\s*\|\s*tail\s+-\d+`"
)


class NoCompleteSuite(unittest.TestCase):
    def test_no_agent_text_names_a_complete_suite(self):
        found = [f"{path.name}: {match[0]}" for path in sorted(PROMPTS.glob("*.md")) for match in COMPLETE.finditer(path.read_text())]
        self.assertEqual(found, [])

    def test_no_agent_text_hides_a_complete_suite_behind_tail(self):
        found = [
            f"{path.name}: {match[0]}"
            for path in sorted(PROMPTS.glob("*.md"))
            for match in PIPED_COMPLETE.finditer(path.read_text())
        ]
        self.assertEqual(found, [])

    def test_the_search_finds_the_commands_it_is_for(self):
        for command in ("npx vitest run", "npx vitest", "npx vitest run --coverage", "npm test", "npm run test", "pytest -q", "{{PY}} -m pytest -q"):
            self.assertTrue(COMPLETE.search(f"run `{command}` now"), command)
        for command in ("npx vitest run <test files>", "npx vitest run tests/a.test.ts", "npm test tests/a.test.ts | tail -20", "{{PY}} -m pytest -q {{DIR}}/probes/<file>"):
            self.assertFalse(COMPLETE.search(f"run `{command}` now"), command)
        self.assertFalse(PIPED_COMPLETE.search("run `npm test tests/a.test.ts | tail -20` now"))
        self.assertTrue(PIPED_COMPLETE.search("run `npm test | tail -20` now"))

    def test_no_agent_text_names_a_tail_command_that_does_not_exist(self):
        found = [path.name for path in sorted(PROMPTS.glob("*.md")) if re.search(r"\btail-\d", path.read_text())]
        self.assertEqual(found, [])

    def test_every_stage_that_runs_tests_gets_the_rule(self):
        self.assertIn("never a complete suite", (PROMPTS / "field-guide.md").read_text())
        for name in ("build.md", "fix.md", "redesign.md", "review.md", "ui-review.md"):
            with self.subTest(name):
                self.assertIn("{{GUIDE}}", (PROMPTS / name).read_text())


if __name__ == "__main__":
    unittest.main()
