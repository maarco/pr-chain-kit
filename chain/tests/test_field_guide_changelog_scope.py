"""The field guide judges changelog edits by the PR's net diff."""
from pathlib import Path

guide = Path(__file__).resolve().parents[1] / "prompts/field-guide.md"
text = " ".join(guide.read_text().split())

assert "`git diff base...head`" in text, "the changelog rule must use the PR net diff"
assert "an edit that a later commit in the branch undoes is not a finding" in text, \
    "an undone branch edit must not be reported"
assert "attribution rule stays per commit" in text, \
    "commit-message attribution must remain a per-commit check"
print("test_field_guide_changelog_scope: PASS")
