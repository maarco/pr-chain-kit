"""Validate decisions before the workflow takes issue actions."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from issue_preflight import (
    InvalidDecision,
    apply_decision,
    read_decision,
    review_issue,
    write_review_brief,
)


def test_decision_validation():
    decision = {
        "outcome": "CLOSE_DUPLICATE",
        "explanation": "The other issue covers the same behavior.",
        "evidence": [{"reference": "#12", "finding": "The same inputs and expected behavior are covered."}],
        "unverified": [],
        "related_issue": 12,
        "related_pr": None,
        "comment": "Covered by #12.",
    }
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "decision.json"

        def validate(value):
            path.write_text(json.dumps(value))
            return read_decision(path, 10)

        assert validate(decision) == decision
        for change in (
            {"related_issue": 10}, {"evidence": []}, {"comment": ""},
            {"unverified": ["The remaining behavior"]}, {"outcome": []},
            {"outcome": "COVERED_BY_OPEN_PR", "related_pr": None},
        ):
            try:
                validate({**decision, **change})
            except InvalidDecision:
                continue
            raise AssertionError(f"invalid decision accepted: {change}")


def test_review_brief_includes_evidence_and_result_locations():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        prompt = root / "prompt.md"
        prompt.write_text("Review the issue.")
        brief = root / "brief.md"
        write_review_brief(
            prompt, brief, issue_number=10, issue_path=root / "issue.json",
            issues_path=root / "issues.json", prs_path=root / "prs.json",
            result_path=root / "decision.json", checkout=root / "checkout", base="abc123",
        )
        text = brief.read_text()
        assert "Review the issue." in text
        for name in ("issue.json", "issues.json", "prs.json", "decision.json", "abc123"):
            assert name in text


def test_actions_wait_for_open_pr_and_comment_before_close():
    calls = []
    decision = {
        "outcome": "CLOSE_DUPLICATE", "related_issue": 12, "related_pr": None,
        "comment": "Covered by #12.", "evidence": [{"reference": "#12", "finding": "The requests match."}],
    }
    kwargs = {
        "get_issue": lambda number: {"number": number, "id": f"I_{number}", "state": "OPEN"},
        "get_pr": lambda number: {
            "number": number, "state": "OPEN",
            "closingIssuesReferences": [{"id": "I_9", "number": 9}, {"id": "I_10", "number": 10}],
        },
        "comment": lambda number, body: calls.append(("comment", number, body)),
        "close": lambda number: calls.append(("close", number)),
    }
    assert apply_decision(decision, 10, **kwargs) == "closed"
    assert [call[0] for call in calls] == ["comment", "close"]
    assert "#12: The requests match." in calls[0][2]
    calls.clear()
    decision = {**decision, "outcome": "COVERED_BY_OPEN_PR", "related_pr": 25}
    assert apply_decision(decision, 10, **kwargs) == {"wait_pr": 25}
    assert calls == []
    kwargs["get_pr"] = lambda number: {
        "number": number, "state": "CLOSED", "closingIssuesReferences": [{"id": "I_10", "number": 10}],
    }
    assert apply_decision(decision, 10, **kwargs) == "retry"


def test_unrelated_open_pr_does_not_park_the_issue():
    actions = []
    decision = {"outcome": "COVERED_BY_OPEN_PR", "related_pr": 25}
    issue = {"number": 10, "state": "OPEN", "id": "I_10"}
    pr = {"number": 25, "state": "OPEN"}
    for candidate in (
        {**pr, "body": "No issue reference"},
        {**pr, "closingIssuesReferences": [None, {"number": 10}]},
        {**pr, "closingIssuesReferences": []},
        {**pr, "closingIssuesReferences": [{"number": 101, "id": "I_101"}]},
        {**pr, "closingIssuesReferences": [{"number": 10, "id": "I_other_repo"}]},
        {**pr, "number": 26, "closingIssuesReferences": [issue]},
    ):
        result = apply_decision(
            decision, 10, get_issue=lambda _: issue, get_pr=lambda _: candidate,
            comment=lambda *args: actions.append(args), close=lambda *args: actions.append(args),
        )
        assert result == "retry", candidate
    assert not actions


def test_duplicate_can_reference_a_closed_issue():
    calls = []
    decision = {
        "outcome": "CLOSE_DUPLICATE", "related_issue": 12, "related_pr": None,
        "comment": "Covered by #12.", "evidence": [{"reference": "#12", "finding": "The requests match."}],
    }
    result = apply_decision(
        decision, 10,
        get_issue=lambda number: {"state": "OPEN" if number == 10 else "CLOSED"},
        get_pr=lambda _number: {},
        comment=lambda number, body: calls.append(("comment", number, body)),
        close=lambda number: calls.append(("close", number)),
    )
    assert result == "closed"
    assert [call[0] for call in calls] == ["comment", "close"]


def test_failed_comment_never_closes_issue():
    calls = []
    decision = {
        "outcome": "CLOSE_FIXED", "comment": "Already fixed.",
        "evidence": [{"reference": "src/app.py", "finding": "The requested behavior exists."}],
    }

    def fail_comment(_number, _body):
        raise RuntimeError("publication failed")

    try:
        apply_decision(
            decision, 10, get_issue=lambda number: {"state": "OPEN"},
            get_pr=lambda number: {"state": "OPEN"}, comment=fail_comment,
            close=lambda number: calls.append(number),
        )
    except RuntimeError:
        pass
    else:
        raise AssertionError("the publication failure must reach the workflow")
    assert calls == []


def test_issue_changed_during_review_is_retried():
    calls = []
    result = apply_decision(
        {"outcome": "CLOSE_FIXED"}, 10,
        get_issue=lambda _: {"state": "OPEN", "updatedAt": "new"},
        get_pr=lambda _: {}, comment=lambda *args: calls.append(args),
        close=lambda *args: calls.append(args), expected_updated_at="old",
    )
    assert result == "retry"
    assert calls == []


def test_failed_review_cannot_reuse_old_result_or_take_action():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "decision.json"
        path.write_text('{"outcome": "BUILD"}')
        calls = []
        try:
            review_issue(
                10, path, run_review=lambda: {"rc": 1}, get_issue=lambda _: {},
                get_pr=lambda _: {}, comment=lambda *args: calls.append(args),
                close=lambda *args: calls.append(args),
            )
        except InvalidDecision:
            pass
        else:
            raise AssertionError("a failed review must stop before building")
        assert not path.exists()
        assert not calls
