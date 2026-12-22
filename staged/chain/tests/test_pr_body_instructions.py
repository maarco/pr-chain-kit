"""Every place a PR author reads states the body sections that review and the merge gate require (#599)."""
import importlib.util
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
REQUIRED = ("Fixes #", "## Fix brief", "Root cause:", "Regression test:", "## How to see it")
TEMPLATES = (".github/pull_request_template.md", "starter-pack/.github/pull_request_template.md")


def gate():
    spec = importlib.util.spec_from_file_location("dod", ROOT / "starter-pack/scripts/pr_gates_dod.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dod"] = mod
    spec.loader.exec_module(mod)
    return mod


def main():
    dod = gate()
    for name in TEMPLATES:
        path = ROOT / name
        assert path.is_file(), f"{name} is missing"
        text = path.read_text(encoding="utf-8")
        assert not [w for w in REQUIRED if w not in text], (name, [w for w in REQUIRED if w not in text])
        if name == ".github/pull_request_template.md":
            changes_fragment_rule = (
                "A user-visible change adds `changes/<issue>.<added|changed|fixed>.md`; "
                "`CHANGELOG.md` is not edited"
            )
            obsolete_changelog_rule = "`CHANGELOG.md` has a line under `## [Unreleased]`"
            assert changes_fragment_rule in text, "kit template must require a changes/ fragment"
            assert obsolete_changelog_rule not in text, "kit template still requires a CHANGELOG.md edit"
        # an unfilled template must not satisfy the gate; a filled one must
        assert not dod._has_fix_brief(text), f"{name}: the unfilled template passes the gate"
        assert not dod._linked_issue_numbers(text), f"{name}: the unfilled template links an issue"
        unclosed = text.replace("Fixes #", "Fixes #599", 1).replace("-->", "")
        assert not dod._has_fix_brief(unclosed), f"{name}: unclosed template comments pass the gate"
        filled = text.replace("## Fix brief\n", "## Fix brief\nRoot cause: a\nRegression test: b\n")
        assert dod._has_fix_brief(filled), f"{name}: a filled template fails the gate"
    for name in ("CONTRIBUTING.md", "SOFTWARE_DEVELOPMENT_LIFECYCLE.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert not [w for w in REQUIRED if w not in text], (name, [w for w in REQUIRED if w not in text])
    starter = (ROOT / "starter-pack/README.md").read_text(encoding="utf-8")
    starter_sections = (
        "Every PR body has `Fixes #N`, `## Fix brief` (`Root cause:` and "
        "`Regression test:`), and `## How to see it`."
    )
    assert starter_sections in starter, "starter-pack README omits required PR body sections"
    adopt_template = "Copy `.github/CODEOWNERS`, `.github/pull_request_template.md`"
    assert adopt_template in starter, "starter-pack README does not tell adopters to copy the template"
    sdlc = (ROOT / "SOFTWARE_DEVELOPMENT_LIFECYCLE.md").read_text(encoding="utf-8")
    assert not re.search(r'--body "Fixes #\d+"', sdlc), "the gh pr create example has a body the gate rejects"
    body_file_copy = "cp .github/pull_request_template.md pr-body.md"
    assert body_file_copy in sdlc, "the lifecycle guide does not create the body file used by gh pr create"
    body_file_start = sdlc.index(body_file_copy)
    body_file_command = sdlc.index("--body-file pr-body.md")
    assert body_file_start < body_file_command, "the lifecycle guide creates its body file after using it"
    assert "Fill in the required sections in `pr-body.md`" in sdlc[body_file_start:body_file_command]
    fenced_example = (
        "Example:\n"
        "```html\n"
        "<!-- unclosed comment marker shown in the example\n"
        "```\n"
        "## Fix brief\n"
        "Root cause: visible behavior\n"
        "Regression test: test_example.py\n"
    )
    assert dod._has_fix_brief(fenced_example), "a comment marker in a fenced example hides a visible Fix brief"
    longer_fenced_example = (
        "Example:\n"
        "```html\n"
        "<!-- unclosed comment marker inside the example\n"
        "````\n"
        "## Fix brief\n"
        "Root cause: visible behavior\n"
        "Regression test: test_example.py\n"
    )
    assert dod._has_fix_brief(longer_fenced_example), "a longer valid closing fence hides a visible Fix brief"
    line_ending_example = (
        "Example:\n"
        "```html\n"
        "<!-- unclosed comment marker in the fenced example\n"
        "```\n"
        "## Fix brief\n"
        "Root cause: visible behavior\n"
        "Regression test: test_example.py\n"
    )
    for line_ending in ("\r\n", "\r"):
        assert dod._has_fix_brief(line_ending_example.replace("\n", line_ending)), (
            f"a {line_ending!r} line ending hides a visible Fix brief after a fence"
        )
    code_only_examples = (
        "```markdown\n## Fix brief\nRoot cause: sample\nRegression test: test_example.py\n```\n",
        "```markdown\n## Fix brief\nRoot cause: sample\nRegression test: test_example.py\n",
        "`## Fix brief\nRoot cause: sample\nRegression test: test_example.py`",
        "    ## Fix brief\n    Root cause: sample\n    Regression test: test_example.py\n",
        "\t## Fix brief\n\tRoot cause: sample\n\tRegression test: test_example.py\n",
        "## Fix brief\n    Root cause: sample\n    Regression test: test_example.py\n",
        "<pre>\n## Fix brief\nRoot cause: sample\nRegression test: test_example.py\n</pre>\n",
        "<div>\n## Fix brief\nRoot cause: sample\nRegression test: test_example.py\n</div>\n",
    )
    for example in code_only_examples:
        code_only_data = dod.PRData(
            title="fix(example): require a visible brief",
            body=example,
            commits=(),
            changed_files=(),
            unresolved_threads=0,
            review_comment_bodies=(),
            default_branch="main",
            default_branch_head="",
            merge_base_sha="",
            commits_behind_base=0,
        )
        assert dod._check_spec_or_fix_brief(code_only_data), "code example satisfied the Fix brief gate"
    visible_after_code = (
        (
            "    <!-- unclosed marker inside an indented example\n\n"
            "## Fix brief\nRoot cause: visible behavior\nRegression test: test_example.py\n"
        ),
        (
            ">     <!-- unclosed marker inside quoted indented code\n\n"
            "## Fix brief\nRoot cause: visible behavior\nRegression test: test_example.py\n"
        ),
        (
            "> ```html\n> <!-- unclosed marker inside quoted code\n> ```\n\n"
            "## Fix brief\nRoot cause: visible behavior\nRegression test: test_example.py\n"
        ),
        (
            "<pre>\n## Fix brief\nRoot cause: sample\nRegression test: sample\n</pre>\n\n"
            "## Fix brief\nRoot cause: visible behavior\nRegression test: test_example.py\n"
        ),
    )
    for example in visible_after_code:
        assert dod._has_fix_brief(example), "hidden example content hid a visible Fix brief"
    inline_code_example = (
        "`<!--` is the HTML comment opener.\n\n"
        "## Fix brief\nRoot cause: visible behavior\nRegression test: test_example.py\n"
    )
    inline_data = dod.PRData(
        title="fix(example): preserve a visible brief",
        body=inline_code_example,
        commits=(),
        changed_files=(),
        unresolved_threads=0,
        review_comment_bodies=(),
        default_branch="main",
        default_branch_head="",
        merge_base_sha="",
        commits_behind_base=0,
    )
    assert not dod._check_spec_or_fix_brief(inline_data), "inline code hid a visible Fix brief"
    escaped_visible_examples = (
        "\\` is a literal backtick.\n\n"
        + "## Fix brief\nRoot cause: visible behavior\nRegression test: test_example.py\n`",
        "\\<!-- is a literal HTML opener.\n\n"
        + "## Fix brief\nRoot cause: visible behavior\nRegression test: test_example.py\n",
    )
    for example in escaped_visible_examples:
        assert dod._has_fix_brief(example), "an escaped literal delimiter hid a visible Fix brief"
    malformed_fence_example = (
        "Example of a malformed fence opener:\n"
        "```language` extra backtick makes this invalid\n"
        "## Fix brief\nRoot cause: visible behavior\nRegression test: test_example.py\n"
    )
    assert dod._has_fix_brief(malformed_fence_example), "an invalid fence opener hid a visible Fix brief"
    inline_code_boundary_example = (
        "Example: a single literal tick at paragraph end: `\n\n"
        "## Fix brief\nRoot cause: visible behavior\nRegression test: `test_example.py`\n"
    )
    assert dod._has_fix_brief(inline_code_boundary_example), "an inline code span crossed a paragraph boundary"
    indented_visible_fields = (
        "## Fix brief\n  Root cause: visible behavior\n  Regression test: test_example.py\n"
    )
    assert dod._has_fix_brief(indented_visible_fields), "visible fields with Markdown indentation failed the gate"
    list_html_block = (
        "- <div>\n  ## Fix brief\n  Root cause: hidden\n  Regression test: hidden\n  </div>\n"
    )
    assert not dod._has_fix_brief(list_html_block), "a brief inside a list HTML block passed the gate"
    inline_html_before_brief = (
        "<span>context</span>\n"
        "## Fix brief\nRoot cause: visible behavior\nRegression test: test_example.py\n"
    )
    assert dod._has_fix_brief(inline_html_before_brief), "inline HTML hid a visible Fix brief"
    inline_html_in_paragraph = (
        "Preamble\n<span>\ninline marker\n</span>\n"
        "## Fix brief\nRoot cause: visible behavior\nRegression test: test_example.py\n"
    )
    assert dod._has_fix_brief(inline_html_in_paragraph), "inline HTML in a paragraph hid a visible Fix brief"
    inline_html_in_quote_paragraph = (
        "> Preamble\n<span>\ninline marker\n</span>\n"
        "## Fix brief\nRoot cause: visible behavior\nRegression test: test_example.py\n"
    )
    assert dod._has_fix_brief(inline_html_in_quote_paragraph), "inline HTML after a quoted paragraph hid a visible Fix brief"
    inline_html_in_list_paragraph = (
        "- Preamble\n<span>\ninline marker\n</span>\n"
        "## Fix brief\nRoot cause: visible behavior\nRegression test: test_example.py\n"
    )
    assert dod._has_fix_brief(inline_html_in_list_paragraph), "inline HTML after a list paragraph hid a visible Fix brief"
    inline_html_block = (
        "<span>\n## Fix brief\nRoot cause: sample\nRegression test: sample\n</span>\n"
    )
    assert not dod._has_fix_brief(inline_html_block), "a Fix brief inside a raw HTML block passed the gate"
    multiline_html_block = "<div\n>\n## Fix brief\nRoot cause: sample\nRegression test: sample\n</div>\n"
    assert not dod._has_fix_brief(multiline_html_block), "a Fix brief inside a multiline raw HTML block passed the gate"
    comment_scope_examples = (
        (
            (
                "> <!-- unclosed example comment\n\n"
                "## Fix brief\nRoot cause: visible behavior\nRegression test: test_example.py\n"
            ),
            True,
            "an unclosed comment in a blockquote hid a visible Fix brief",
        ),
        (
            (
                "Preamble <!-- literal, unmatched marker\n\n"
                "## Fix brief\nRoot cause: visible behavior\nRegression test: test_example.py\n"
            ),
            True,
            "an unmatched inline marker in paragraph text hid a visible Fix brief",
        ),
        (
            (
                "- <!-- unclosed comment\n\n"
                "  ## Fix brief\n  Root cause: hidden\n  Regression test: hidden\n  -->\n"
            ),
            False,
            "a Fix brief inside a list HTML comment passed the gate",
        ),
        (
            (
                "Preamble <!-- inline marker in this paragraph\n\n"
                "## Fix brief\nRoot cause: visible behavior\n"
                "Regression test: test_example.py\n\n"
                "This is another paragraph with literal marker -->\n"
            ),
            True,
            "an inline comment crossed a blank paragraph boundary",
        ),
        (
            (
                "Preamble <!-- marker before the heading\n"
                "## Fix brief\n"
                "Root cause: visible behavior\n"
                "Regression test: test_example.py\n"
                "This is another line with literal marker -->\n"
            ),
            True,
            "an inline comment crossed an ATX heading boundary",
        ),
        (
            (
                "> Preamble <!-- inline marker in this quote paragraph\n\n"
                "## Fix brief\nRoot cause: visible behavior\n"
                "Regression test: test_example.py\n\n"
                "This is outside the quote: -->\n"
            ),
            True,
            "an inline comment crossed a blockquote boundary",
        ),
        (
            (
                "- Preamble <!-- inline marker in this list paragraph\n\n"
                "## Fix brief\nRoot cause: visible behavior\n"
                "Regression test: test_example.py\n\n"
                "This is outside the list: -->\n"
            ),
            True,
            "an inline comment crossed a list boundary",
        ),
        (
            (
                "## Fix brief\nVisible context <!-- an active comment\n"
                "Root cause: hidden behavior\n"
                "Regression test: hidden_test.py -->\n"
            ),
            False,
            "a Fix brief inside a same-paragraph inline comment passed the gate",
        ),
    )
    for example, expected, message in comment_scope_examples:
        assert dod._has_fix_brief(example) is expected, message
    escaped_code_only_examples = (
        "\\\\`## Fix brief\nRoot cause: sample\nRegression test: test_example.py`",
        "\\\\<!-- hidden\n## Fix brief\nRoot cause: sample\nRegression test: test_example.py\n",
    )
    for example in escaped_code_only_examples:
        assert not dod._has_fix_brief(example), "an active delimiter after an escaped backslash passed the gate"
    long_inline_run = (
        "Preamble `" + "`" * 8191 + "\n\n"
        "## Fix brief\nRoot cause: visible\nRegression test: test_example.py\n"
    )
    performance_script = "\n".join(
        (
            "import importlib.util",
            "import sys",
            f"source = {str(ROOT / 'starter-pack/scripts/pr_gates_dod.py')!r}",
            "spec = importlib.util.spec_from_file_location('dod_perf', source)",
            "dod = importlib.util.module_from_spec(spec)",
            "sys.modules[spec.name] = dod",
            "spec.loader.exec_module(dod)",
            f"body = {long_inline_run!r}",
            "assert dod._has_fix_brief(body)",
        )
    )
    try:
        subprocess.run(
            [sys.executable, "-B", "-c", performance_script],
            cwd=ROOT,
            check=True,
            capture_output=True,
            timeout=2,
        )
    except subprocess.TimeoutExpired as exc:
        raise AssertionError("a long unmatched backtick run stalled Fix brief checking") from exc
    print("PR body instructions: templates and docs state the required sections: ok")


if __name__ == "__main__":
    main()
