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
        pr_reads = []
        board.gh_cache["list:open"] = (time.time() - 61, [pull("old pull request")])

        def refresh_pr(_which):
            pr_reads.append("open")
            pr_started.set()
            time.sleep(2)
            pr_finished.set()
            return [pull("new pull request")]

        board.pr_rows = refresh_pr
        stale_prs = get("/api/prs?state=open")
        assert stale_prs.get("refreshing") is True, stale_prs
        assert stale_prs["age"] >= 60 and stale_prs["prs"][0]["title"] == "old pull request", stale_prs
        assert pr_started.wait(1) and pr_finished.wait(10), "the one background GitHub read did not finish"
        fresh_prs = get("/api/prs?state=open")
        assert fresh_prs["refreshing"] is False and fresh_prs["prs"][0]["title"] == "new pull request", fresh_prs
        assert pr_reads == ["open"], pr_reads

        work.mkdir(exist_ok=True)
        board.CHECKOUT = work
        origin_reads = []
        board.subprocess.run = lambda argv, **_kwargs: (origin_reads.append(argv) or SimpleNamespace(stdout=""))
        refresh_started, finish_refresh = threading.Event(), threading.Event()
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
            time.sleep(3.1)
            second_issues = get("/api/issues?state=open")
            assert second_issues["refreshing"], second_issues
            assert sum("ls-remote" in argv for argv in origin_reads) == 1, origin_reads
        finally:
            finish_refresh.set()
            deadline = time.monotonic() + 5
            while "ilist:open" in board.gh_busy and time.monotonic() < deadline:
                time.sleep(0.01)

        issue_started, issue_failed = threading.Event(), threading.Event()
        issue_reads = []
        board.gh_cache["ilist:open"] = (
            time.time() - 91,
            [{"number": 737, "title": "old issue", "updatedAt": "2026-12-29T12:00:00Z"}],
        )

        def fail_issue(_which):
            issue_reads.append("open")
            issue_started.set()
            time.sleep(0.2)
            issue_failed.set()
            raise RuntimeError("GitHub refused the read")

        board.issue_rows = fail_issue
        stale_issues = get("/api/issues?state=open")
        assert stale_issues.get("refreshing") is True, stale_issues
        assert stale_issues["age"] >= 90 and stale_issues["issues"][0]["title"] == "old issue", stale_issues
        assert issue_started.wait(1) and issue_failed.wait(5), "the failing background GitHub read did not run"
        deadline = time.monotonic() + 5
        while "ilist:open" in board.gh_busy and time.monotonic() < deadline:
            time.sleep(0.01)
        failed_issues = get("/api/issues?state=open")
        assert failed_issues.get("refreshing") is False, failed_issues
        assert failed_issues["age"] >= 90 and failed_issues["warning"], failed_issues
        assert failed_issues["issues"][0]["title"] == "old issue" and issue_reads == ["open"], failed_issues
    finally:
        server.shutdown()
        server.server_close()

issues_page = (ROOT / "chain/board/issues.html").read_text(encoding="utf-8")
poll_lines = [line for line in issues_page.splitlines() if "listRefreshPolled" in line]
assert any("if(r.refreshing&&!listRefreshPolled)" in line for line in poll_lines), poll_lines
assert any("else if(!r.refreshing)" in line for line in poll_lines), poll_lines

print("issue 737 board refresh: PASS")
