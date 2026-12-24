"""A failed or disabled PyPI job must not hold back a tag release."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / ".github/workflows/release.yml").read_text()


def job(name):
    match = re.search(rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  \S|\Z)", WORKFLOW)
    assert match, f"release workflow must define the {name} job"
    return match.group(1)


pypi_job = job("pypi")
github_release_job = job("github-release")
needs = re.search(r"(?m)^    needs:\s*(.+)$", github_release_job)
assert needs, "GitHub releases must keep their build and classification prerequisites"
dependencies = set(re.findall(r"[\w-]+", needs.group(1).split("#", 1)[0]))
assert {"classify", "build"} <= dependencies, "GitHub releases must wait for classification and build"
assert "pypi" not in dependencies, "a failed or skipped PyPI job must not block a GitHub release"
assert re.search(r"(?m)^    if:.*vars\.PYPI_PUBLISH\s*==\s*'true'", pypi_job), (
    "PyPI publishing must remain gated by PYPI_PUBLISH"
)

print("GitHub release is independent of optional PyPI publishing")
