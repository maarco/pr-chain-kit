"""Nightly tag classification preserves manual releases with the same subject prefix."""
import importlib.util
import os
import subprocess
import tempfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / ".github/workflows/release.yml").read_text()
NIGHTLY_WORKFLOW = (ROOT / ".github/workflows/nightly.yml").read_text()
spec = importlib.util.spec_from_file_location("nightly_release", ROOT / "chain/nightly_release.py")
nr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nr)

assert "chore(release): v" in WORKFLOW, "release workflow must recognize nightly release commits"
assert "outputs:\n      nightly:" in WORKFLOW, "release workflow must expose the nightly tag classification"
assert "if: needs.classify.outputs.nightly != 'true'" in WORKFLOW, (
    "nightly tags must skip the manual tag release jobs"
)
classify_job = WORKFLOW.split("\n  classify:\n", 1)[1].split("\n  ci:\n", 1)[0]
classifier_script = textwrap.dedent(classify_job.split("        run: |\n", 1)[1])


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def classify(repo, commit):
    output = repo / "github-output"
    output.unlink(missing_ok=True)
    env = os.environ | {"GITHUB_SHA": commit, "GITHUB_OUTPUT": str(output)}
    subprocess.run(["bash", "-e", "-o", "pipefail", "-c", classifier_script], cwd=repo, env=env, check=True)
    return output.read_text().strip()


repo = Path(tempfile.mkdtemp(prefix="release-kind--"))
git(repo, "init", "-q", "-b", "main")
git(repo, "config", "user.name", "probe")
git(repo, "config", "user.email", "probe@example.invalid")
(repo / "pr_chain_kit").mkdir()
(repo / "pr_chain_kit/__init__.py").write_text('__version__ = "1.2.3"\n')
(repo / "CHANGELOG.md").write_text("## [1.2.3]\n- Release note.\n")
git(repo, "add", ".")
git(repo, "commit", "-q", "-m", "chore(release): v1.2.3")
manual_commit = git(repo, "rev-parse", "HEAD")
git(repo, "tag", "v1.2.3")
manual_classification = classify(repo, manual_commit)
assert manual_classification == "nightly=false", (
    f"valid hand-pushed v1.2.3 release classified as {manual_classification}"
)
assert "Pr-Chain-Release: nightly" in WORKFLOW, "release classification must use a nightly commit marker"
assert '"Pr-Chain-Release: nightly"' in NIGHTLY_WORKFLOW, "nightly release commits must carry the marker"
assert nr.base_of("v1.2.3", repo) == manual_commit, "manual release tags must use their tagged commit as the base"

(repo / "pr_chain_kit/__init__.py").write_text('__version__ = "1.2.4"\n')
git(repo, "add", ".")
git(repo, "commit", "-q", "-m", "chore(release): v1.2.4", "-m", "Pr-Chain-Release: nightly")
nightly_commit = git(repo, "rev-parse", "HEAD")
git(repo, "tag", "v1.2.4")
assert classify(repo, nightly_commit) == "nightly=true", "marked nightly release tags must skip manual publishing"
assert nr.base_of("v1.2.4", repo) == manual_commit, "nightly release tags must use their parent as the base"
print("nightly tags skip manual publishing while matching manual releases remain eligible")
