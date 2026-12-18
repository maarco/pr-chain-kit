"""Distinct same-named check runs must all pass before merge flow proceeds."""


def test_distinct_same_named_runs_cannot_hide_failures_or_pending_checks():
    from merge_flow import green, ready_prs

    failed = {"__typename": "CheckRun", "name": "ci", "conclusion": "FAILURE", "startedAt": "1", "databaseId": 11}
    passed = {"__typename": "CheckRun", "name": "ci", "conclusion": "SUCCESS", "startedAt": "2", "databaseId": 22}
    pending = {"__typename": "CheckRun", "name": "ci", "conclusion": None, "startedAt": None, "databaseId": 33}
    for checks in ([failed, passed], [passed, failed], [passed, pending]):
        assert not green(checks, ())
        assert not green(checks, ("ci",))
        assert ready_prs([{"number": 1, "reviewDecision": "APPROVED", "statusCheckRollup": checks}]) == []
    assert green([passed, passed], ("ci",))
    assert not green([], ())
    assert not green([passed], ("ci", "missing"))
