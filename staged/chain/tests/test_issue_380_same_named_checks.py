"""The latest same-named check run controls merge-flow readiness."""


def test_latest_distinct_same_named_run_controls_merge_flow_readiness():
    from merge_flow import green, ready_prs

    failed = {"__typename": "CheckRun", "name": "ci", "conclusion": "FAILURE", "startedAt": "1", "databaseId": 11}
    passed = {"__typename": "CheckRun", "name": "ci", "conclusion": "SUCCESS", "startedAt": "2", "databaseId": 22}
    pending = {"__typename": "CheckRun", "name": "ci", "conclusion": None, "startedAt": None, "databaseId": 33}

    item = {"number": 1, "reviewDecision": "APPROVED", "statusCheckRollup": [failed, passed]}
    assert ready_prs([item], ("ci",)) == [1]
    assert green([failed, passed], ("ci",))
    assert green([passed, failed], ("ci",))
    assert not green([passed, pending], ("ci",))
    assert green([passed, passed], ("ci",))
    assert not green([], ())
    assert not green([passed], ("ci", "missing"))


def test_newest_same_named_run_wins_when_rollup_is_out_of_order():
    from merge_flow import green

    older_failure = {
        "__typename": "CheckRun",
        "name": "ci",
        "conclusion": "FAILURE",
        "startedAt": "1",
        "databaseId": 11,
    }
    newer_success = {
        "__typename": "CheckRun",
        "name": "ci",
        "conclusion": "SUCCESS",
        "startedAt": "2",
        "databaseId": 22,
    }

    assert green([newer_success, older_failure], ("ci",))


def test_newest_check_run_wins_over_older_same_named_status_context():
    from merge_flow import ready_prs

    item = {
        "number": 5,
        "reviewDecision": "APPROVED",
        "statusCheckRollup": [
            {
                "__typename": "CheckRun",
                "name": "ci",
                "conclusion": "SUCCESS",
                "createdAt": "2026-12-18T11:00:00Z",
                "startedAt": "2026-12-18T11:00:00Z",
                "databaseId": 42,
            },
            {
                "__typename": "StatusContext",
                "context": "ci",
                "state": "FAILURE",
                "createdAt": "2026-12-18T10:00:00Z",
            },
        ],
    }

    assert ready_prs([item], ("ci",)) == [5]


def test_latest_repeated_status_context_stays_newest_after_check_run():
    from merge_flow import ready_prs

    item = {
        "number": 6,
        "reviewDecision": "APPROVED",
        "statusCheckRollup": [
            {
                "__typename": "StatusContext",
                "context": "ci",
                "state": "SUCCESS",
                "createdAt": "2026-12-18T10:00:00Z",
            },
            {
                "__typename": "CheckRun",
                "name": "ci",
                "conclusion": "FAILURE",
                "createdAt": "2026-12-18T11:00:00Z",
                "startedAt": "2026-12-18T11:00:00Z",
                "databaseId": 43,
            },
            {
                "__typename": "StatusContext",
                "context": "ci",
                "state": "SUCCESS",
                "createdAt": "2026-12-18T12:00:00Z",
            },
        ],
    }

    assert ready_prs([item], ("ci",)) == [6]


def test_higher_database_id_breaks_same_timestamp_tie():
    from merge_flow import ready_prs

    newer_success = {
        "__typename": "CheckRun",
        "databaseId": 102,
        "name": "ci",
        "conclusion": "SUCCESS",
        "startedAt": "2026-12-18T11:00:00Z",
    }
    older_failure = {
        "__typename": "CheckRun",
        "databaseId": 101,
        "name": "ci",
        "conclusion": "FAILURE",
        "startedAt": "2026-12-18T11:00:00Z",
    }
    item = {"number": 1, "reviewDecision": "APPROVED", "statusCheckRollup": [newer_success, older_failure]}

    assert ready_prs([item], ("ci",)) == [1]


def test_newer_queued_run_uses_creation_time_over_older_status_context():
    from merge_flow import latest_results, ready_prs

    item = {
        "number": 1,
        "reviewDecision": "APPROVED",
        "statusCheckRollup": [
            {
                "__typename": "CheckRun",
                "name": "ci",
                "conclusion": None,
                "createdAt": "2026-12-18T10:30:00Z",
                "startedAt": None,
            },
            {
                "__typename": "StatusContext",
                "context": "ci",
                "state": "FAILURE",
                "createdAt": "2026-12-18T10:00:00Z",
            },
        ],
    }

    assert latest_results(item["statusCheckRollup"]) == {"ci": None}
    assert ready_prs([item], ("ci",)) == []


def test_older_queued_run_does_not_mask_newer_success():
    from merge_flow import ready_prs

    item = {
        "number": 1,
        "isDraft": False,
        "reviewDecision": "APPROVED",
        "statusCheckRollup": [
            {
                "__typename": "CheckRun",
                "databaseId": 101,
                "name": "tests",
                "conclusion": None,
                "status": "QUEUED",
                "createdAt": "2026-12-18T10:00:00Z",
                "startedAt": None,
            },
            {
                "__typename": "CheckRun",
                "databaseId": 102,
                "name": "tests",
                "conclusion": "SUCCESS",
                "createdAt": "2026-12-18T11:00:00Z",
                "startedAt": "2026-12-18T11:01:00Z",
            },
        ],
    }

    assert ready_prs([item], ("tests",)) == [1]


def test_untimed_run_cannot_override_newer_known_failure():
    from merge_flow import latest_results, ready_prs

    item = {
        "number": 2,
        "reviewDecision": "APPROVED",
        "statusCheckRollup": [
            {
                "__typename": "CheckRun",
                "name": "ci",
                "conclusion": "SUCCESS",
                "createdAt": None,
                "startedAt": "2026-12-18T12:00:00Z",
            },
            {
                "__typename": "CheckRun",
                "name": "ci",
                "conclusion": "FAILURE",
                "createdAt": "2026-12-18T11:00:00Z",
                "startedAt": "2026-12-18T11:01:00Z",
            },
        ],
    }

    assert latest_results(item["statusCheckRollup"]) == {"ci": None}
    assert ready_prs([item], ("ci",)) == []


def test_started_at_does_not_order_runs_without_ids_or_creation_times():
    from merge_flow import ready_prs

    item = {
        "number": 77,
        "reviewDecision": "APPROVED",
        "statusCheckRollup": [
            {"__typename": "CheckRun", "name": "ci", "conclusion": "FAILURE",
             "createdAt": None, "startedAt": "2026-12-18T11:00:00Z"},
            {"__typename": "CheckRun", "name": "ci", "conclusion": "SUCCESS",
             "createdAt": None, "startedAt": "2026-12-18T12:00:00Z"},
        ],
    }

    assert ready_prs([item], ("ci",)) == []
