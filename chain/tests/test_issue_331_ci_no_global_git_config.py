"""#331: no workflow step writes global git config. Run by hand on a real machine to reproduce CI, a
`git config --global user.name ci` step replaced that machine's own identity, and its commits went out as `ci`.
The tests job gets the git identity and default branch from job-scoped environment variables instead."""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
workflows = sorted(ROOT.glob(".github/workflows/*.yml")) + sorted(ROOT.glob("starter-pack/.github/workflows/*.yml"))
assert workflows, "no workflows found"
for wf in workflows:
    for n, line in enumerate(wf.read_text().splitlines(), 1):
        assert not re.search(r"git\s+config\s+--global", line), f"{wf.relative_to(ROOT)}:{n} writes global git config: {line.strip()}"

ci = (ROOT / ".github/workflows/ci.yml").read_text()
for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "GIT_CONFIG_COUNT"):
    assert re.search(rf"^\s+{name}:", ci, re.M), f"ci.yml does not set {name} for the tests job"
print("PASS")
