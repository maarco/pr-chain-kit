"""The nightly release target must exist on origin before GitHub creates its tag."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / ".github/workflows/nightly.yml").read_text()
PUBLISH = WORKFLOW.split("      - name: Publish\n", 1)[1].split("        env:\n", 1)[0]
push = 'git push origin "$RELEASE_COMMIT:refs/heads/$RELEASE_REF"'
create = 'gh release create "$TAG" --target "$RELEASE_COMMIT"'
assert push in PUBLISH, "publish must make the local release commit reachable from origin"
assert PUBLISH.index(push) < PUBLISH.index(create), "push the release commit before GitHub resolves its target"
assert 'trap \'git push origin --delete "$RELEASE_REF" || true\' EXIT' in PUBLISH, (
    "remove the temporary remote branch after release creation, including on failure"
)
print("nightly release target is uploaded before release creation and the temporary ref is cleaned up")
