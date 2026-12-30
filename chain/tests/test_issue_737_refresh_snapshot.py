"""#737: an in-flight refresh must remain visible in the list response."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import tempfile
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

    def wait_for_refresh(_number):
        deadline = time.monotonic() + 2
        while "list:open" in board.gh_busy and time.monotonic() < deadline:
            time.sleep(0.001)

    board.chain_state = wait_for_refresh
    pull_result = board.pr_list("open")

    board.gh_cache["ilist:open"] = (
        time.time() - 91,
        [{"number": 737, "title": "old issue", "updatedAt": "2026-12-29T12:00:00Z"}],
    )
    board.issue_rows = lambda _which: [{"number": 737, "title": "new issue", "updatedAt": "2026-12-29T12:00:00Z"}]
    board.issue_pr_references = lambda _fresh=False, with_meta=False: ({}, None, False) if with_meta else {}

    def issue_view(row, _refs, _branch_status=""):
        deadline = time.monotonic() + 2
        while "ilist:open" in board.gh_busy and time.monotonic() < deadline:
            time.sleep(0.001)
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

    def fail_pr_refresh(_which):
        time.sleep(0.1)
        raise RuntimeError("GitHub refused the read")

    board.pr_rows = fail_pr_refresh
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

    def fail_issue_refresh(_which):
        time.sleep(0.1)
        raise RuntimeError("GitHub refused the read")

    board.issue_rows = fail_issue_refresh
    failed_issue_result = board.issue_list("open")
    assert (
        failed_issue_result["refreshing"] is False
        and failed_issue_result["warning"]
        and failed_issue_result["issues"][0]["title"] == "old issue after failed refresh"
    ), failed_issue_result

print("issue 737 refresh snapshot: PASS")
