"""#1176: a check row without backticks is still a decision, and a rejected verdict is kept."""
import pathlib
import unittest
from contextlib import redirect_stdout
from io import StringIO

from test_issue_774_optional_red_checks import HEAD, OPTIONAL, OptionalCheckReview

RED = [{"name": OPTIONAL, "state": "red"}]


def verdict(row, accepts="- behavior - met by x.py:1 - proven by test"):
    return (f"PASS\nhead {HEAD}\nAccepts:\n{accepts}\nOptional check decisions:\n{row}\n"
            "Commands:\n- focused check\nNot read: none\nFindings:\nnone\nFollow-up: none\n")


class UnbacktickedRowTest(OptionalCheckReview):
    def missing(self, row, issue="", **kw):
        return self.pc.missing_optional_check_reviews(verdict(row, **kw), RED, issue)

    def test_row_without_backticks_counts(self):
        for row in (f"- {OPTIONAL} — unrelated: the threads were resolved by a bot.",
                    f"- **{OPTIONAL}**: unrelated, the threads were resolved by a bot.",
                    f"- {OPTIONAL} (optional check run): unrelated, the threads were resolved by a bot."):
            self.assertEqual(self.missing(row), [], row)

    def test_another_checks_row_does_not_count(self):
        for row in (f"- {OPTIONAL}-extra: unrelated, the threads were resolved by a bot.",
                    f"- {OPTIONAL} (linux runner): unrelated: this is another check.",
                    f"- other: unrelated, {OPTIONAL} is not what this is about."):
            self.assertEqual(self.missing(row), [OPTIONAL], row)

    def test_longer_active_check_row_does_not_count_for_short_name(self):
        long_name = f"{OPTIONAL} (optional check run)"
        row = f"- {long_name}: unrelated, the threads were resolved by a bot."
        attention = [{"name": OPTIONAL, "state": "red"}, {"name": long_name, "state": "red"}]
        self.assertEqual(self.pc.missing_optional_check_reviews(verdict(row), attention), [OPTIONAL], row)

    def test_successful_longer_check_row_does_not_count_for_red_prefix(self):
        long_name = f"{OPTIONAL} failed"
        self.rollup.append({"__typename": "CheckRun", "name": long_name, "status": "COMPLETED",
                            "conclusion": "SUCCESS", "databaseId": 104})
        _evidence, attention = self.pc.ci_evidence(HEAD, include_attention=True)
        row = f"- {long_name} — unrelated: this is a separate successful check."
        self.assertEqual(self.pc.missing_optional_check_reviews(verdict(row), attention), [OPTIONAL], row)

    def test_ambiguous_longer_check_name_still_disambiguates_red_prefix(self):
        self.pc.kit.CHECKS = ("required",)
        self.rollup = [
            {"__typename": "CheckRun", "name": "required", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"__typename": "CheckRun", "name": "build", "status": "COMPLETED", "conclusion": "FAILURE",
             "databaseId": 401},
            {"__typename": "CheckRun", "name": "build failed", "status": "COMPLETED", "conclusion": "SUCCESS",
             "databaseId": 402},
            {"__typename": "CheckRun", "name": "build failed", "status": "COMPLETED", "conclusion": "FAILURE",
             "databaseId": 402},
        ]
        _evidence, attention = self.pc.ci_evidence(HEAD, include_attention=True)
        row = "- build failed — unrelated: the longer check is separate."
        self.assertEqual(self.pc.missing_optional_check_reviews(verdict(row), attention), ["build"], row)

    def test_required_longer_check_row_does_not_count_for_red_prefix(self):
        self.pc.kit.CHECKS = ("build failed",)
        self.rollup = [
            {"__typename": "CheckRun", "name": "build failed", "status": "COMPLETED",
             "conclusion": "SUCCESS", "databaseId": 201},
            {"__typename": "CheckRun", "name": "build", "status": "COMPLETED",
             "conclusion": "FAILURE", "databaseId": 202},
        ]
        _evidence, attention = self.pc.ci_evidence(HEAD, include_attention=True)
        row = "- build failed — unrelated: this is the required check."
        self.assertEqual(self.pc.missing_optional_check_reviews(verdict(row), attention), ["build"], row)

    def test_casefold_collision_does_not_count_for_distinct_check(self):
        self.pc.kit.CHECKS = ("required",)
        self.rollup = [
            {"__typename": "CheckRun", "name": "required", "status": "COMPLETED",
             "conclusion": "SUCCESS", "databaseId": 301},
            {"__typename": "CheckRun", "name": "straße", "status": "COMPLETED",
             "conclusion": "FAILURE", "databaseId": 302},
            {"__typename": "CheckRun", "name": "strasse", "status": "COMPLETED",
             "conclusion": "SUCCESS", "databaseId": 303},
        ]
        _evidence, attention = self.pc.ci_evidence(HEAD, include_attention=True)
        row = "- strasse — unrelated: this green check is separate."
        self.assertEqual(self.pc.missing_optional_check_reviews(verdict(row), attention), ["straße"], row)

    def test_ascii_case_distinct_check_names_do_not_match(self):
        attention = [{"name": "build", "state": "red"}, {"name": "BUILD", "state": "other"}]
        row = "- BUILD — unrelated: this uppercase check succeeded."
        self.assertEqual(self.pc.missing_optional_check_reviews(verdict(row), attention), ["build"], row)

    def test_backticked_name_in_explanation_does_not_match_row(self):
        row = "- other-check — unrelated: the `screenshot-proof` job is outside this change."
        self.assertEqual(self.missing(row), [OPTIONAL], row)

    def test_issue_name_match_is_case_sensitive(self):
        attention = [{"name": "build", "state": "red"}, {"name": "BUILD", "state": "other"}]
        row = "- build — unrelated: this is a separate check."
        text = verdict(row)
        self.assertEqual(
            self.pc.missing_optional_check_reviews(text, attention, "The BUILD check is unrelated."), [], row
        )

    def test_issue_mention_of_longer_check_does_not_name_red_prefix(self):
        self.pc.kit.CHECKS = ("ci/tests",)
        self.rollup = [
            {"__typename": "CheckRun", "name": "ci/tests", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"__typename": "CheckRun", "name": "build", "status": "COMPLETED", "conclusion": "FAILURE"},
            {"__typename": "CheckRun", "name": "build failed", "status": "COMPLETED", "conclusion": "SUCCESS"},
        ]
        _evidence, attention = self.pc.ci_evidence(HEAD, include_attention=True)
        row = "- build — unrelated: this is a distinct check."
        text = verdict(row, accepts="- build behavior - met by x.py:1 - proven by test")
        self.assertEqual(
            self.pc.missing_optional_check_reviews(text, attention, "The build failed check is already green."), [], row
        )

    def test_finding_for_case_distinct_check_does_not_count(self):
        attention = [{"name": "build", "state": "red"}, {"name": "BUILD", "state": "other"}]
        text = verdict(
            "- build — caused by this pull request: this change caused the failure.",
            accepts="- build - met by x.py:1 - proven by this test",
        ).replace("PASS\n", "FAIL\n", 1).replace(
            "Findings:\nnone", "Findings:\n- P2 module.py:1 - the BUILD check is unrelated"
        )
        self.assertEqual(
            self.pc.missing_optional_check_reviews(text, attention, "The `build` check is in scope."), ["build"]
        )

    def test_unicode_case_insensitive_match_does_not_merge_distinct_names(self):
        self.rollup = [
            {"__typename": "CheckRun", "name": "ci/tests", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"__typename": "CheckRun", "name": "i", "status": "COMPLETED", "conclusion": "FAILURE"},
            {"__typename": "CheckRun", "name": "İ", "status": "COMPLETED", "conclusion": "SUCCESS"},
        ]
        _evidence, attention = self.pc.ci_evidence(HEAD, include_attention=True)
        for row in ("- İ — unrelated: this is another check.", "- `İ` — unrelated: this is another check."):
            with self.subTest(row=row):
                self.assertEqual(self.pc.missing_optional_check_reviews(verdict(row), attention), ["i"], row)

        issue = "The `i` check is named in this issue."
        decision = "- i — caused by this pull request: this change breaks the check."
        for acceptance in ("- İ - NOT MET", "- `İ` - NOT MET"):
            with self.subTest(acceptance=acceptance):
                text = verdict(decision, accepts=acceptance).replace(
                    "Findings:\nnone", "Findings:\n- P2 i: the issue names this check."
                )
                self.assertEqual(self.pc.missing_optional_check_reviews(text, attention, issue), ["i"], acceptance)

    def test_accepts_row_without_backticks_counts(self):
        row = f"- {OPTIONAL}: also red on the base for another reason, the same test fails there."
        self.assertEqual(self.missing(row, issue=f"The `{OPTIONAL}` check is green.",
                                      accepts=f"- {OPTIONAL} - NOT MET"), [])

    def test_finding_file_path_does_not_count_as_check_name(self):
        name = "lint"
        text = verdict(
            f"- `{name}` — caused by this pull request: this code does not match the check itself.",
            accepts=f"- `{name}` - met by bin/pr-chain:1 - proven by probe",
        ).replace("PASS\n", "FAIL\n", 1).replace(
            "Findings:\nnone", "Findings:\n- P2 lint.py:1 - unrelated file finding - separate trigger"
        )
        attention = [{"name": name, "state": "red"}]
        self.assertEqual(
            self.pc.missing_optional_check_reviews(text, attention, f"The `{name}` check is named by the issue."),
            [name],
        )

    def test_finding_for_longer_check_name_does_not_count_for_red_prefix(self):
        self.pc.kit.CHECKS = ("required",)
        self.rollup = [
            {"__typename": "CheckRun", "name": "required", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"__typename": "CheckRun", "name": "build", "status": "COMPLETED", "conclusion": "FAILURE"},
            {"__typename": "CheckRun", "name": "build failed", "status": "COMPLETED", "conclusion": "SUCCESS"},
        ]
        _evidence, attention = self.pc.ci_evidence(HEAD, include_attention=True)
        decision = "- build — caused by this pull request: this change caused the failure."
        accepts = "- build - met by bin/pr-chain:1 - proven by this test"
        text = verdict(decision, accepts=accepts).replace("PASS\n", "FAIL\n", 1).replace(
            "Findings:\nnone", "Findings:\n- P2 report.py:1 - build failed is a separate green check - probe output"
        )
        self.assertEqual(
            self.pc.missing_optional_check_reviews(text, attention, "The `build` check is in scope."), ["build"]
        )
        exact = text.replace("build failed is a separate green check", "the red check `build` is separate")
        self.assertEqual(
            self.pc.missing_optional_check_reviews(exact, attention, "The `build` check is in scope."), []
        )

    def test_windows_finding_paths_do_not_count_as_check_name(self):
        name = "lint"
        for path in (r"C:\lint:1", r"C:\repo\lint.py:1", r"C:\repo\lint\module.py:1"):
            with self.subTest(path=path):
                text = verdict(
                    f"- `{name}` — caused by this pull request: this code does not match the check itself.",
                    accepts=f"- `{name}` - met by bin/pr-chain:1 - proven by probe",
                ).replace("PASS\n", "FAIL\n", 1).replace(
                    "Findings:\nnone", f"Findings:\n- P2 {path} - unrelated file finding - separate trigger"
                )
                attention = [{"name": name, "state": "red"}]
                self.assertEqual(
                    self.pc.missing_optional_check_reviews(
                        text, attention, f"The `{name}` check is named by the issue."
                    ),
                    [name],
                )

    def test_rejected_verdict_is_kept(self):
        first = verdict("none")
        output = StringIO()
        with redirect_stdout(output):
            self.review_brief([first, first])
        kept = list(self.pc.WORK.rglob("verdict.rejected.md"))
        self.assertEqual([p.read_text() for p in kept], [first])
        self.assertIn("verdict rejected", output.getvalue())
        self.assertIn(OPTIONAL, output.getvalue())

    def test_first_rejected_verdict_is_kept_when_retry_writes_none(self):
        first = verdict("none")
        calls = 0

        def run_agent(_role, _model, _brief, _cwd, outdir, _pr):
            nonlocal calls
            calls += 1
            if calls == 1:
                pathlib.Path(outdir, "verdict.md").write_text(first)
            return {"rc": 0}

        self.pc.run_agent = run_agent
        self.pc.review(774, 1, "review", "reviewer", False)
        kept = list(self.pc.WORK.rglob("verdict.rejected.md"))
        self.assertEqual([p.read_text() for p in kept], [first])

    def test_first_rejected_verdict_is_kept_when_retry_writes_empty(self):
        first = verdict("none")
        calls = 0

        def run_agent(_role, _model, _brief, _cwd, outdir, _pr):
            nonlocal calls
            calls += 1
            pathlib.Path(outdir, "verdict.md").write_text(first if calls == 1 else "")
            return {"rc": 0}

        self.pc.run_agent = run_agent
        self.pc.review(774, 1, "review", "reviewer", False)
        kept = list(self.pc.WORK.rglob("verdict.rejected.md"))
        self.assertEqual([p.read_text() for p in kept], [first])


del OptionalCheckReview

if __name__ == "__main__":
    unittest.main()
