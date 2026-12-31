"""#1035: a build goes on when no test can fail before the change, and the reviewer checks that claim by trying it."""
import pathlib
import unittest

PROMPTS = pathlib.Path(__file__).resolve().parents[1] / "prompts"


def step(name, start, end):
    """One numbered step of a brief as a single line of text, the way an agent reads it."""
    text = (PROMPTS / name).read_text(encoding="utf-8")
    return " ".join(text[text.index(start):text.index(end)].split())


class NoTestCanFailFirst(unittest.TestCase):
    def test_the_shared_field_guide_names_both_exceptions(self):
        rule = step("field-guide.md", "### Repo rules that CI does not catch", "### Lint before you commit")
        self.assertIn("Only red-first exceptions:", rule)
        self.assertIn("weak test over correct code", rule)
        self.assertIn("requested value, text or default already passes its test", rule)

    def test_the_builder_builds_a_repair_of_a_test_or_of_a_value_that_is_right_today(self):
        rule = step("build.md", "4. Red-first:", "5. Break your own work")
        self.assertIn("No test can fail first (the defect is a weak test, or what it asserts holds today)? Build it", rule)
        self.assertIn("`## Checks run` says why", rule)
        self.assertIn("break the code it covers: the old test passes, yours fails", rule)
        weak_test = rule[rule.index("For a weak test"):rule.index("For a value, text or default")]
        self.assertIn("restore code", weak_test)
        self.assertIn("rerun the new test and record it passing", weak_test)
        self.assertLess(weak_test.index("restore code"), weak_test.index("rerun the new test and record it passing"))
        self.assertIn("commit only the test in one commit", weak_test)
        self.assertIn("report and commit message name proof", rule)
        self.assertIn("record the test passing before and after", rule)
        self.assertIn("commit the value change with the test", rule)
        self.assertIn("commit message explain why it could not fail first", rule)
        self.assertIn("Never block", rule)
        report = step("build.md", "`## Checks run` each command", "`## Not done` anything")
        self.assertIn("the failing line of the test before the fix, or why none can fail", report)
        self.assertIn("relevant commit ids", report)

    def test_the_reviewer_repeats_the_proof_instead_of_restoring_the_old_code(self):
        rule = step("review.md", "6. Red-first for a bug fix:", "7. Check the repo rules")
        self.assertIn("old test passes, new one fails; restore code and record both results", rule)
        self.assertIn("record new test passing on restored code", rule)
        self.assertLess(rule.index("restore code and record both results"), rule.index("record new test passing on restored code"))
        self.assertIn("run the exact test on base and head versions", rule)
        self.assertIn("verify requested value", rule)
        self.assertIn("record both outputs", rule)
        self.assertIn("Missing proof is P2", rule)

    def test_every_other_bug_fix_still_needs_a_test_that_fails_first(self):
        self.assertIn("it must fail for the reason the issue describes", step("build.md", "4. Red-first:", "5. Break your own work"))
        self.assertIn("they must fail, and fail for the reason the issue describes",
                      step("review.md", "6. Red-first for a bug fix:", "7. Check the repo rules"))


if __name__ == "__main__":
    unittest.main()
