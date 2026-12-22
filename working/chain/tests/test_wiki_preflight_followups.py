"""The Wiki loop keeps the issue preflight and follow-up filing steps visible."""
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
WIKI = (ROOT / "chain" / "board" / "wiki.html").read_text(encoding="utf-8")


def step_block(name, next_name):
    start = WIKI.index(f" {name}:{{")
    end = WIKI.index(f"\n {next_name}:{{", start)
    return WIKI[start:end]


def lane_ids(name):
    lane = re.search(rf"\['{name}',[^\[]*\[([^\]]*)\]", WIKI)
    assert lane, f"{name} lane is missing"
    return re.findall(r"'([^']+)'", lane.group(1))


def test_issue_preflight_is_before_auto_build_and_explains_outcomes():
    preflight = step_block("preflight", "auto")
    ids = lane_ids("loop")

    assert "t:'Issue Preflight'" in preflight
    assert "issue-preflight.md" in preflight
    assert ids.index("run") < ids.index("preflight") < ids.index("auto")
    for outcome in ("BUILD", "CLOSE_FIXED", "CLOSE_DUPLICATE", "CLOSE_SUPERSEDED", "COVERED_BY_OPEN_PR"):
        assert outcome in preflight


def test_followup_issues_follow_ui_review_and_explain_filed_text():
    followups = step_block("followups", "gate")
    ids = lane_ids("chain")

    assert "t:'Follow-up Issues'" in followups
    assert ids.index("ui") < ids.index("followups") < ids.index("gate")
    assert "Follow-up:" in followups
    assert "Title: Follow-up from #<PR>" in followups
    assert "Body: one fixed sentence and the bullet line" in followups
    assert "not Shown by, Shots or Checked" in followups
    assert "area/webui" in followups


if __name__ == "__main__":
    test_issue_preflight_is_before_auto_build_and_explains_outcomes()
    test_followup_issues_follow_ui_review_and_explain_filed_text()
    print("all wiki step checks passed")
