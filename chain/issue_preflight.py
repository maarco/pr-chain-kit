"""Validate an agent's pre-build decision before it can affect an issue."""
import json


class InvalidDecision(ValueError):
    """The agent did not return a complete, usable decision."""


def write_review_brief(prompt_path, brief_path, *, issue_number, issue_path, issues_path,
                       prs_path, result_path, checkout, base):
    """Make the input and output locations explicit for the review agent."""
    prompt = prompt_path.read_text(encoding="utf-8")
    context = (
        f"\n\n## This review\n\n"
        f"Issue: #{issue_number}\n"
        f"Selected issue and discussion: {issue_path}\n"
        f"Related open and closed issues: {issues_path}\n"
        f"Related open and closed pull requests: {prs_path}\n"
        f"Repository checkout: {checkout}\n"
        f"Base commit: {base}\n"
        f"Result file: {result_path}\n"
    )
    brief_path.write_text(prompt + context, encoding="utf-8")


def read_decision(path, issue_number):
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InvalidDecision("pre-build review result is missing or invalid") from exc
    fields = {"outcome", "explanation", "evidence", "unverified", "related_issue", "related_pr", "comment"}
    outcomes = {"BUILD", "CLOSE_FIXED", "CLOSE_DUPLICATE", "CLOSE_SUPERSEDED", "COVERED_BY_OPEN_PR"}
    if (not isinstance(result, dict) or set(result) != fields
            or not isinstance(result["outcome"], str) or result["outcome"] not in outcomes):
        raise InvalidDecision("pre-build review result has invalid fields or outcome")
    if not isinstance(result["explanation"], str) or not result["explanation"].strip():
        raise InvalidDecision("pre-build review has no explanation")
    evidence = result["evidence"]
    if not isinstance(evidence, list) or not evidence:
        raise InvalidDecision("pre-build review has no evidence")
    for item in evidence:
        if (not isinstance(item, dict) or set(item) != {"reference", "finding"}
                or any(not isinstance(item[key], str) or not item[key].strip() for key in item)):
            raise InvalidDecision("pre-build review evidence is incomplete")
    if (not isinstance(result["unverified"], list)
            or any(not isinstance(item, str) or not item.strip() for item in result["unverified"])):
        raise InvalidDecision("pre-build review unverified requirements are invalid")
    if not isinstance(result["comment"], str):
        raise InvalidDecision("pre-build review comment is invalid")
    for name in ("related_issue", "related_pr"):
        value = result[name]
        if value is not None and (type(value) is not int or value < 1):
            raise InvalidDecision(f"pre-build review {name} is invalid")
    outcome = result["outcome"]
    if outcome.startswith("CLOSE_") and (not result["comment"].strip() or result["unverified"]):
        raise InvalidDecision("closure requires an explanation and no unverified requirements")
    if outcome == "CLOSE_DUPLICATE" and (
            result["related_issue"] is None or result["related_issue"] == issue_number):
        raise InvalidDecision("duplicate requires a different related issue")
    if outcome == "COVERED_BY_OPEN_PR" and result["related_pr"] is None:
        raise InvalidDecision("open-PR outcome requires a pull request")
    return result


def apply_decision(decision, issue_number, *, get_issue, get_pr, comment, close, expected_updated_at=None):
    """Apply a reviewed result with current GitHub state, returning the workflow route.

    The caller supplies ownership-checked, retryable publication functions.
    """
    outcome = decision["outcome"]
    current = get_issue(issue_number)
    if current.get("state", "").upper() != "OPEN":
        return "closed"
    if expected_updated_at is not None and current.get("updatedAt") != expected_updated_at:
        return "retry"
    if outcome == "BUILD":
        return "build"
    if outcome == "COVERED_BY_OPEN_PR":
        number = decision["related_pr"]
        pr = get_pr(number)
        if pr.get("number") != number or pr.get("state", "").upper() != "OPEN":
            return "retry"
        # A different repository can have an issue with the same number.
        issue_id = current.get("id")
        if current.get("number") != issue_number or not isinstance(issue_id, str) or not issue_id:
            return "retry"
        for ref in pr.get("closingIssuesReferences") or []:
            if isinstance(ref, dict) and ref.get("id") == issue_id:
                return {"wait_pr": number}
        return "retry"
    if outcome == "CLOSE_DUPLICATE":
        related = get_issue(decision["related_issue"])
        if related.get("state", "").upper() not in ("OPEN", "CLOSED"):
            return "retry"
    evidence = "\n".join(
        f"- {item['reference']}: {item['finding']}" for item in decision["evidence"]
    )
    body = f"{decision['comment'].strip()}\n\nEvidence:\n{evidence}"
    comment(issue_number, body)
    close(issue_number)
    return "closed"


def review_issue(issue_number, result_path, *, run_review, get_issue, get_pr, comment, close,
                 expected_updated_at=None):
    """Run the review and apply its decision only after a successful result."""
    result_path.unlink(missing_ok=True)
    result = run_review()
    if result.get("rc") != 0:
        raise InvalidDecision("pre-build review agent did not complete successfully")
    decision = read_decision(result_path, issue_number)
    return apply_decision(
        decision, issue_number, get_issue=get_issue, get_pr=get_pr,
        comment=comment, close=close, expected_updated_at=expected_updated_at,
    )
