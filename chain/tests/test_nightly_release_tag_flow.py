"""Nightly release tags must not enter the hand-pushed tag release workflow."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / ".github/workflows/release.yml").read_text()
assert "chore(release): v" in WORKFLOW, "release workflow must recognize nightly release commits"
assert "outputs:\n      nightly:" in WORKFLOW, "release workflow must expose the nightly tag classification"
assert "if: needs.classify.outputs.nightly != 'true'" in WORKFLOW, (
    "nightly tags must skip the manual tag release jobs"
)
print("nightly release tags are excluded from manual tag publishing")
