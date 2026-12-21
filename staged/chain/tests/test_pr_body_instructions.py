"""Every place a PR author reads states the body sections that review and the merge gate require (#599)."""
import importlib.util
import pathlib
import re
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
        # an unfilled template must not satisfy the gate; a filled one must
        assert not dod._has_fix_brief(text), f"{name}: the unfilled template passes the gate"
        assert not dod._linked_issue_numbers(text), f"{name}: the unfilled template links an issue"
        filled = text.replace("## Fix brief\n", "## Fix brief\nRoot cause: a\nRegression test: b\n")
        assert dod._has_fix_brief(filled), f"{name}: a filled template fails the gate"
    for name in ("CONTRIBUTING.md", "SOFTWARE_DEVELOPMENT_LIFECYCLE.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert not [w for w in REQUIRED if w not in text], (name, [w for w in REQUIRED if w not in text])
    sdlc = (ROOT / "SOFTWARE_DEVELOPMENT_LIFECYCLE.md").read_text(encoding="utf-8")
    assert not re.search(r'--body "Fixes #\d+"', sdlc), "the gh pr create example has a body the gate rejects"
    print("PR body instructions: templates and docs state the required sections: ok")


if __name__ == "__main__":
    main()
