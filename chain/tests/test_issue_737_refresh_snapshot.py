"""#737: an in-flight refresh must remain visible in the list response."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

with tempfile.TemporaryDirectory(prefix="board737-snapshot-") as tmp:
    work = Path(tmp) / "work"
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(work))
    loader = importlib.machinery.SourceFileLoader("board_issue_737_snapshot", str(ROOT / "bin/pr-chain-board"))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(board)
    board.WORK = work
    board.refresh_pick = lambda: None
    board.tok_maps = lambda: ({}, {})
    board.usd_maps = lambda: ({}, {})
    board.checks = lambda _checks: {"ok": 0, "fail": 0, "wait": 0}
    board.lock_info = lambda _n: None
    board.control_view = lambda _n: None
    live_gh_refresh = board.gh_refresh
    refresh_events = {}

    def tracked_gh_refresh(key, args):
        try:
            live_gh_refresh(key, args)
        finally:
            if event := refresh_events.get(key):
                event.set()

    board.gh_refresh = tracked_gh_refresh

    def pull(title):
        return {
            "number": 737,
            "title": title,
            "author": {"login": "builder"},
            "headRefName": "fix/737",
            "isDraft": False,
            "state": "OPEN",
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "APPROVED",
            "labels": [],
            "mergedAt": None,
            "closedAt": None,
            "updatedAt": "2026-12-29T12:00:00Z",
            "additions": 1,
            "deletions": 0,
            "changedFiles": 1,
            "statusCheckRollup": [],
            "headRefOid": "a" * 40,
        }

    board.gh_cache["list:open"] = (time.time() - 61, [pull("old pull request")])
    board.pr_rows = lambda _which: [pull("new pull request")]
    refresh_events["list:open"] = threading.Event()

    def wait_for_refresh(_number):
        assert refresh_events["list:open"].wait(5), "the pull request refresh did not settle"

    board.chain_state = wait_for_refresh
    pull_result = board.pr_list("open")

    board.gh_cache["ilist:open"] = (
        time.time() - 91,
        [{"number": 737, "title": "old issue", "updatedAt": "2026-12-29T12:00:00Z"}],
    )
    board.issue_rows = lambda _which: [{"number": 737, "title": "new issue", "updatedAt": "2026-12-29T12:00:00Z"}]
    board.issue_pr_references = lambda _fresh=False, with_meta=False: ({}, None, False) if with_meta else {}
    refresh_events["ilist:open"] = threading.Event()

    def issue_view(row, _refs, _branch_status=""):
        assert refresh_events["ilist:open"].wait(5), "the issue refresh did not settle"
        return {"n": row["number"], "title": row["title"], "at": row["updatedAt"], "prs": []}

    board.issue_row = issue_view
    issue_result = board.issue_list("open")
    pulls_ok = (
        pull_result["prs"][0]["title"] == "old pull request"
        and pull_result["age"] >= 60
        and pull_result["refreshing"] is True
    )
    issues_ok = (
        issue_result["issues"][0]["title"] == "old issue"
        and issue_result["age"] >= 90
        and issue_result["refreshing"] is True
    )

    board.gh_cache["ilist:open"] = (
        time.time() - 10,
        [{"number": 737, "title": "fresh issue list", "updatedAt": "2026-12-29T12:00:00Z"}],
    )
    refs_at = time.time() - 125
    board.issue_rows = lambda _which: [{"number": 737, "title": "fresh issue list", "updatedAt": "2026-12-29T12:00:00Z"}]
    board.issue_pr_references = lambda _fresh=False, with_meta=False: ({}, refs_at, True) if with_meta else {}
    board.issue_row = lambda row, _refs, _branch_status="": {"n": row["number"], "title": row["title"], "at": row["updatedAt"]}
    board.tok_maps = lambda: ({}, {})
    board.usd_maps = lambda: ({}, {})
    old_refs_result = board.issue_list("open")
    assert old_refs_result["age"] >= 125 and old_refs_result["refreshing"] is True, old_refs_result
    board.issue_pr_references = lambda _fresh=False, with_meta=False: ({}, None, False) if with_meta else {}
    board.issue_row = issue_view
    assert pulls_ok and issues_ok, {"pulls": pull_result, "issues": issue_result}

    board.gh_cache["list:open"] = (time.time() - 61, [pull("old pull request after failed refresh")])
    board.chain_state = lambda _number: None
    pr_failure_started, release_pr_failure = threading.Event(), threading.Event()
    refresh_events["list:open"] = threading.Event()

    def fail_pr_refresh(_which):
        pr_failure_started.set()
        release_pr_failure.wait()
        raise RuntimeError("GitHub refused the read")

    board.pr_rows = fail_pr_refresh
    stale_pull_result = board.pr_list("open")
    assert stale_pull_result["refreshing"] is True, stale_pull_result
    assert stale_pull_result["prs"][0]["title"] == "old pull request after failed refresh", stale_pull_result
    assert pr_failure_started.wait(5), "the failing pull request refresh did not start"
    release_pr_failure.set()
    assert refresh_events["list:open"].wait(10), "the failed pull request refresh did not settle"
    failed_pull_result = board.pr_list("open")
    assert (
        failed_pull_result["refreshing"] is False
        and failed_pull_result["warning"]
        and failed_pull_result["prs"][0]["title"] == "old pull request after failed refresh"
    ), failed_pull_result

    board.gh_cache["ilist:open"] = (
        time.time() - 91,
        [{"number": 737, "title": "old issue after failed refresh", "updatedAt": "2026-12-29T12:00:00Z"}],
    )
    board.issue_row = lambda row, _refs, _branch_status="": {
        "n": row["number"], "title": row["title"], "at": row["updatedAt"], "prs": []
    }
    issue_failure_started, release_issue_failure = threading.Event(), threading.Event()
    refresh_events["ilist:open"] = threading.Event()

    def fail_issue_refresh(_which):
        issue_failure_started.set()
        release_issue_failure.wait()
        raise RuntimeError("GitHub refused the read")

    board.issue_rows = fail_issue_refresh
    stale_issue_result = board.issue_list("open")
    assert stale_issue_result["refreshing"] is True, stale_issue_result
    assert stale_issue_result["issues"][0]["title"] == "old issue after failed refresh", stale_issue_result
    assert issue_failure_started.wait(5), "the failing issue refresh did not start"
    release_issue_failure.set()
    assert refresh_events["ilist:open"].wait(10), "the failed issue refresh did not settle"
    failed_issue_result = board.issue_list("open")
    assert (
        failed_issue_result["refreshing"] is False
        and failed_issue_result["warning"]
        and failed_issue_result["issues"][0]["title"] == "old issue after failed refresh"
    ), failed_issue_result

print("issue 737 refresh snapshot: PASS")
