"""Review and fix briefs reject weakening required CI gates."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REQUIRED = ("accept more results", "required test job", "p1")
PROMPTS = ("review.md", "addendum.md", "fix.md", "redesign.md")


def test_required_check_policy_is_explicit():
    for name in PROMPTS:
        text = (ROOT / "chain" / "prompts" / name).read_text().lower()
        missing = [term for term in REQUIRED if term not in text]
        assert not missing, f"{name}: missing {missing}"


if __name__ == "__main__":
    test_required_check_policy_is_explicit()
    print("required CI gate policy: ok")
