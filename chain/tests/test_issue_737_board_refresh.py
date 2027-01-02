"""#737: list refresh status reaches the board without retrying a failed GitHub read."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]

with tempfile.TemporaryDirectory(prefix="board737-") as tmp:
    work = Path(tmp) / "work"
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(work))
    loader = importlib.machinery.SourceFileLoader("board_issue_737", str(ROOT / "bin/pr-chain-board"))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(board)
    board.WORK = work
    live_issue_pr_references = board.issue_pr_references
    live_issue_branch_statuses = board.issue_branch_statuses
    live_gh_refresh = board.gh_refresh
    refresh_events = {}

    def tracked_gh_refresh(key, args):
        try:
            live_gh_refresh(key, args)
        finally:
            if event := refresh_events.get(key):
                event.set()

    board.gh_refresh = tracked_gh_refresh
    board.refresh_pick = lambda: None
    board.tok_maps = lambda: ({}, {})
    board.usd_maps = lambda: ({}, {})
    board.chain_state = lambda _n: None
    board.checks = lambda _checks: {"ok": 0, "fail": 0, "wait": 0}
    board.lock_info = lambda _n: None
    board.control_view = lambda _n: None
    board.issue_pr_references = lambda _fresh=False, with_meta=False: ({}, None, False) if with_meta else {}
    board.issue_row = lambda row, _refs, _branch_status="": {
        "n": row["number"], "title": row["title"], "at": row["updatedAt"], "prs": [],
        "chain": "", "chain_why": "", "labels": [], "who": [],
    }

    server = board.BoardHTTPServer(("127.0.0.1", 0), board.H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    def get(path):
        with urllib.request.urlopen(base + path, timeout=10) as response:
            return json.load(response)

    def pull(title):
        return {
            "number": 737, "title": title, "author": {"login": "builder"}, "headRefName": "fix/737",
            "isDraft": False, "state": "OPEN", "mergeStateStatus": "CLEAN", "reviewDecision": "APPROVED",
            "labels": [], "mergedAt": None, "closedAt": None, "updatedAt": "2026-12-29T12:00:00Z",
            "additions": 1, "deletions": 0, "changedFiles": 1, "statusCheckRollup": [], "headRefOid": "a" * 40,
        }

    try:
        pr_started, pr_finished = threading.Event(), threading.Event()
        pr_release = threading.Event()
        refresh_events["list:open"] = threading.Event()
        pr_reads = []
        board.gh_cache["list:open"] = (time.time() - 61, [pull("old pull request")])

        def refresh_pr(_which):
            pr_reads.append("open")
            pr_started.set()
            pr_release.wait()
            pr_finished.set()
            return [pull("new pull request")]

        board.pr_rows = refresh_pr
        stale_prs = get("/api/prs?state=open")
        assert stale_prs.get("refreshing") is True, stale_prs
        assert stale_prs["age"] >= 60 and stale_prs["prs"][0]["title"] == "old pull request", stale_prs
        assert pr_started.wait(5), "the one background GitHub read did not start"
        assert not pr_finished.is_set(), "the held GitHub read finished before release"
        pr_release.set()
        assert refresh_events["list:open"].wait(10), "the one background GitHub read did not finish"
        fresh_prs = get("/api/prs?state=open")
        assert fresh_prs["refreshing"] is False and fresh_prs["prs"][0]["title"] == "new pull request", fresh_prs
        assert pr_reads == ["open"], pr_reads

        work.mkdir(exist_ok=True)
        board.CHECKOUT = work
        origin_reads = []
        branch_started = threading.Event()

        def read_origin(argv, **_kwargs):
            origin_reads.append(argv)
            branch_started.set()
            return SimpleNamespace(stdout="")

        board.subprocess.run = read_origin
        refresh_started, finish_refresh = threading.Event(), threading.Event()
        refresh_events["ilist:open"] = threading.Event()
        board.gh_cache["ilist:open"] = (
            time.time() - 91,
            [{"number": 737, "title": "cached issue", "state": "OPEN", "updatedAt": "2026-12-29T12:00:00Z"}],
        )

        def refresh_issues(_which):
            refresh_started.set()
            finish_refresh.wait(30)
            return [{"number": 737, "title": "fresh issue", "state": "OPEN", "updatedAt": "2026-12-30T12:00:00Z"}]

        board.issue_rows = refresh_issues
        try:
            first_issues = get("/api/issues?state=open")
            assert refresh_started.wait(1) and first_issues["refreshing"], first_issues
            assert branch_started.wait(5), "the cold branch-status lookup did not start"
            second_issues = get("/api/issues?state=open")
            assert second_issues["refreshing"], second_issues
            assert sum("ls-remote" in argv for argv in origin_reads) == 1, origin_reads
        finally:
            finish_refresh.set()
            assert refresh_events["ilist:open"].wait(10), "the held issue refresh did not finish"

        issue_started, issue_failed = threading.Event(), threading.Event()
        issue_release = threading.Event()
        refresh_events["ilist:open"] = threading.Event()
        issue_reads = []
        board.gh_cache["ilist:open"] = (
            time.time() - 91,
            [{"number": 737, "title": "old issue", "updatedAt": "2026-12-29T12:00:00Z"}],
        )

        def fail_issue(_which):
            issue_reads.append("open")
            issue_started.set()
            issue_release.wait()
            issue_failed.set()
            raise RuntimeError("GitHub refused the read")

        board.issue_rows = fail_issue
        stale_issues = get("/api/issues?state=open")
        assert stale_issues.get("refreshing") is True, stale_issues
        assert stale_issues["age"] >= 90 and stale_issues["issues"][0]["title"] == "old issue", stale_issues
        assert issue_started.wait(5), "the failing background GitHub read did not start"
        issue_release.set()
        assert issue_failed.wait(5), "the held failing GitHub read did not finish"
        assert refresh_events["ilist:open"].wait(10), "the failed issue refresh did not settle"
        failed_issues = get("/api/issues?state=open")
        assert failed_issues.get("refreshing") is False, failed_issues
        assert failed_issues["age"] >= 90 and failed_issues["warning"], failed_issues
        assert failed_issues["issues"][0]["title"] == "old issue" and issue_reads == ["open"], failed_issues

        def stale_count_snapshot():
            return {"data": {"repository": {"issues": {"totalCount": 1}, "pullRequests": {"totalCount": 1}}}}

        def cached_issue_references():
            return [{"number": 737, "body": ""}]

        def verify_expired_source(path, key, cached, expected_refreshing, expected_title):
            board.gh_cache.clear()
            board.gh_errors.clear()
            board.gh_failed_at.clear()
            board.gh_busy.clear()
            for cache_key, (age, value) in cached.items():
                board.gh_cache[cache_key] = (time.time() - age, value)
            entered, release, response_ready = threading.Event(), threading.Event(), threading.Event()
            fetches = []
            last_good = board.gh_cache[key][1]

            def held_fetch(fetch_key, _args):
                fetches.append(fetch_key)
                entered.set()
                release.wait(5)
                board.gh_cache[fetch_key] = (time.time(), last_good)
                board.gh_errors.discard(fetch_key)
                board.gh_failed_at.pop(fetch_key, None)
                return last_good

            board.gh_fetch = held_fetch
            answers = []

            def request():
                try:
                    answers.append(get(path))
                except Exception as exc:
                    answers.append(exc)
                finally:
                    response_ready.set()

            worker = threading.Thread(target=request)
            worker.start()
            try:
                assert entered.wait(1), f"{key}: the background read did not start"
                returned_while_refreshing = response_ready.wait(0.5)
            finally:
                release.set()
                worker.join(5)
            assert returned_while_refreshing, f"{key}: endpoint waited for its expired cache refresh"
            assert len(answers) == 1 and isinstance(answers[0], dict), answers
            result = answers[0]
            rows = result.get("prs", result.get("issues", []))
            assert rows and rows[0]["title"] == expected_title, result
            assert result["refreshing"] is expected_refreshing, result
            assert fetches == [key], fetches

        board.issue_pr_references = live_issue_pr_references
        board.issue_branch_statuses = lambda *_args, **_kwargs: {}
        verify_expired_source(
            "/api/prs?state=open",
            "list:open",
            {"list:open": (601, [pull("saved pull request")] )},
            True,
            "saved pull request",
        )
        verify_expired_source(
            "/api/issues?state=open",
            "ilist:open",
            {
                "ilist:open": (601, [{"number": 737, "title": "saved issue", "updatedAt": "2026-12-29T12:00:00Z"}]),
                "repocounts": (10, stale_count_snapshot()),
                "issue-pr-references": (10, cached_issue_references()),
            },
            True,
            "saved issue",
        )
        verify_expired_source(
            "/api/issues?state=open",
            "repocounts",
            {
                "ilist:open": (10, [{"number": 737, "title": "saved issue", "updatedAt": "2026-12-29T12:00:00Z"}]),
                "repocounts": (601, stale_count_snapshot()),
                "issue-pr-references": (10, cached_issue_references()),
            },
            False,
            "saved issue",
        )
        verify_expired_source(
            "/api/issues?state=open",
            "issue-pr-references",
            {
                "ilist:open": (10, [{"number": 737, "title": "saved issue", "updatedAt": "2026-12-29T12:00:00Z"}]),
                "repocounts": (10, stale_count_snapshot()),
                "issue-pr-references": (601, cached_issue_references()),
            },
            True,
            "saved issue",
        )

        board.gh_cache.clear()
        board.gh_errors.clear()
        board.gh_failed_at.clear()
        board.gh_busy.clear()
        board.gh_cache["ilist:open"] = (
            time.time() - 91,
            [{"number": 737, "title": "saved issue", "state": "OPEN", "updatedAt": "2026-12-29T12:00:00Z"}],
        )
        board.gh_cache["repocounts"] = (time.time() - 1, stale_count_snapshot())
        board.gh_cache["issue-pr-references"] = (time.time() - 1, cached_issue_references())
        board.issue_pr_references = lambda _fresh=False, with_meta=False: ({}, time.time() - 1, False)
        board.issue_branch_statuses = live_issue_branch_statuses
        board.issue_branch_status_cache.update(key=None, at=0.0, statuses={}, failed=False, busy=False, checked_at=0.0)
        branch_started, branch_release = threading.Event(), threading.Event()
        cached_issues = [{"number": 737, "title": "saved issue", "state": "OPEN", "updatedAt": "2026-12-29T12:00:00Z"}]

        def cached_issue_state(_key, _ttl, _args, _fresh=False):
            return cached_issues, time.time() - 91, False

        def held_branch_status(*_args, **_kwargs):
            branch_started.set()
            branch_release.wait()
            return SimpleNamespace(stdout="")

        board.gh_json_state = cached_issue_state
        board.subprocess.run = held_branch_status
        answers, response_ready = [], threading.Event()

        def issue_request():
            try:
                answers.append(get("/api/issues?state=open&fresh=1"))
            finally:
                response_ready.set()

        worker = threading.Thread(target=issue_request)
        worker.start()
        try:
            assert branch_started.wait(5), "cold branch-status lookup did not start"
            returned_while_branch_pending = response_ready.wait(2)
        finally:
            branch_release.set()
            worker.join(5)
        assert returned_while_branch_pending, "the cached issue response waited for branch-status lookup"
        assert len(answers) == 1 and answers[0]["refreshing"] is True, answers
        assert answers[0]["issues"][0]["title"] == "saved issue", answers
        with board.issue_branch_status_condition:
            assert board.issue_branch_status_condition.wait_for(
                lambda: not board.issue_branch_status_cache["busy"], timeout=5
            ), "the held branch status refresh did not settle"
    finally:
        server.shutdown()
        server.server_close()

issues_page = (ROOT / "chain/board/issues.html").read_text(encoding="utf-8")
poll_lines = [line for line in issues_page.splitlines() if "listRefreshPolled" in line]
assert any("if(r.refreshing&&!listRefreshPolled)" in line for line in poll_lines), poll_lines
assert any("else if(!r.refreshing)" in line for line in poll_lines), poll_lines
assert "scheduleDetailRefresh(n)" in issues_page, "issue details do not poll a pending branch status refresh"

print("issue 737 board refresh: PASS")
