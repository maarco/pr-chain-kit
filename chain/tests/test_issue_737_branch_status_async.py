"""#737: issue detail returns while branch status refresh runs in the background."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

with tempfile.TemporaryDirectory(prefix="board737-branch-status-") as tmp:
    work = Path(tmp) / "work"
    work.mkdir()
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(work))
    loader = importlib.machinery.SourceFileLoader(
        "board_issue_737_branch_status", str(ROOT / "bin/pr-chain-board")
    )
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(board)
    board.WORK = work
    board.CHECKOUT = work
    board.tok_maps = lambda: ({}, {})
    board.usd_maps = lambda: ({}, {})
    board.issue_chain = lambda _number: None
    board.budget_estimate = lambda _number: None
    board.issue_pr_references = lambda _fresh=False: {}

    issue = {
        "number": 737,
        "title": "Keep the board responsive during branch status checks",
        "state": "OPEN",
        "author": {"login": "builder"},
        "labels": [],
        "assignees": [],
        "createdAt": "2026-12-29T12:00:00Z",
        "updatedAt": "2026-12-30T12:00:00Z",
        "closedAt": None,
        "closedByPullRequestsReferences": [],
        "comments": [],
        "url": "https://github.com/maarco/pr-chain-kit/issues/737",
        "body": "",
    }

    def read_issue(_key, _ttl, _args, _fresh=False):
        board.gh_cache["issue:737"] = (time.time(), issue)
        return issue

    board.gh_json = read_issue
    board.gh_cache["issue:737"] = (time.time(), issue)
    board.gh_errors.clear()
    board.issue_branch_status_cache.update(
        key=None, at=0.0, statuses={}, failed=False, busy=False, checked_at=0.0
    )

    lookup_started = threading.Event()
    release_lookup = threading.Event()
    lookups = []

    def slow_branch_status(_issue_states):
        lookups.append("read")
        lookup_started.set()
        release_lookup.wait()
        return {737: "Open PR #1112"}

    board.read_issue_branch_statuses = slow_branch_status
    answers = []
    response_ready = threading.Event()

    def request_detail():
        try:
            answers.append(board.issue_detail(737, fresh=True))
        finally:
            response_ready.set()

    request = threading.Thread(target=request_detail)
    request.start()
    try:
        assert lookup_started.wait(5), "the cold branch status refresh did not start"
        returned_while_lookup_pending = response_ready.wait(2)
        if returned_while_lookup_pending:
            same_key_statuses = board.issue_branch_statuses([issue], fresh=True, background=True)
            assert same_key_statuses == {}, same_key_statuses
            assert lookups == ["read"], lookups
    finally:
        release_lookup.set()
        request.join(5)
    assert returned_while_lookup_pending, "issue detail waited for a fresh branch status lookup"
    assert len(answers) == 1 and answers[0]["branch_status_refreshing"] is True, answers
    assert answers[0]["branch_status"] == "", answers
    assert lookups == ["read"], lookups

    with board.issue_branch_status_condition:
        assert board.issue_branch_status_condition.wait_for(
            lambda: not board.issue_branch_status_cache["busy"], timeout=5
        ), "the branch status refresh did not settle"
    fresh_detail = board.issue_detail(737)
    assert fresh_detail["branch_status"] == "Open PR #1112", fresh_detail
    assert fresh_detail["branch_status_refreshing"] is False, fresh_detail
    assert fresh_detail["branch_status_warning"] == "", fresh_detail

    cache_key = ((737, "OPEN"),)
    old_status = "Open PR #1112"
    old_at = time.time() - 120
    board.issue_branch_status_cache.update(
        key=cache_key, at=old_at, statuses={737: old_status}, failed=False, busy=False, checked_at=old_at
    )
    failure_started = threading.Event()
    failure_release = threading.Event()
    failed_reads = []

    def fail_branch_status(_issue_states):
        failed_reads.append("read")
        failure_started.set()
        failure_release.wait()
        raise RuntimeError("GitHub refused the branch lookup")

    board.read_issue_branch_statuses = fail_branch_status
    stale_detail = board.issue_detail(737)
    assert stale_detail["branch_status"] == old_status, stale_detail
    assert stale_detail["branch_status_refreshing"] is True, stale_detail
    assert failure_started.wait(5), "the expired branch status was not refreshed"
    failure_release.set()
    with board.issue_branch_status_condition:
        assert board.issue_branch_status_condition.wait_for(
            lambda: not board.issue_branch_status_cache["busy"], timeout=5
        ), "the failed branch status refresh did not settle"
    failed_detail = board.issue_detail(737)
    assert failed_detail["branch_status"] == old_status, failed_detail
    assert failed_detail["branch_status_refreshing"] is False, failed_detail
    assert failed_detail["branch_status_warning"], failed_detail
    assert failed_reads == ["read"], failed_reads

    board.issue_branch_status_cache["checked_at"] = time.time() - board.ISSUE_BRANCH_STATUS_TTL - 1
    retry_started = threading.Event()
    retry_release = threading.Event()

    def retry_branch_status(_issue_states):
        retry_started.set()
        retry_release.wait()
        return {737: "Open PR #2222"}

    board.read_issue_branch_statuses = retry_branch_status
    retry_detail = board.issue_detail(737)
    assert retry_detail["branch_status"] == old_status, retry_detail
    assert retry_detail["branch_status_refreshing"] is True, retry_detail
    assert retry_started.wait(5), "the expired failure backoff did not retry branch discovery"
    retry_release.set()
    with board.issue_branch_status_condition:
        assert board.issue_branch_status_condition.wait_for(
            lambda: not board.issue_branch_status_cache["busy"], timeout=5
        ), "the branch status retry did not settle"
    retried_detail = board.issue_detail(737)
    assert retried_detail["branch_status"] == "Open PR #2222", retried_detail
    assert retried_detail["branch_status_warning"] == "", retried_detail

print("issue 737 branch status async: PASS")
