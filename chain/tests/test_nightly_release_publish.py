"""Nightly publishing must create the release and tag together to avoid orphan tags."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / ".github/workflows/nightly.yml").read_text()
PUBLISH = WORKFLOW.split("      - name: Publish\n", 1)[1].split("        env:\n", 1)[0]
assert 'gh release create "$TAG"' in PUBLISH, "nightly publishing must create the GitHub release"
assert '--target "$RELEASE_COMMIT"' in PUBLISH, "release creation must target the prepared release commit"
assert "dist/*" not in PUBLISH, "asset uploads make release creation a multi-step draft flow"
assert "git push origin \"refs/tags/$TAG\"" not in PUBLISH, (
    "do not push the tag before release creation; a failed release would strand an orphan tag"
)
print("nightly tag and GitHub release are created in one operation")
