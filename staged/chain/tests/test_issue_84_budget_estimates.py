"""Issue budget estimates keep model and compute costs separate."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import time

import fixture_config

root = pathlib.Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("board", str(root / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", loader))
loader.exec_module(board)

board.spend_runs = lambda: [
    {"pr": 100, "ts": "2026-11-29T10:00:00", "end": False, "role": "review", "secs": 60, "tok": 10,
     "usd": 2.0, "compute_usd": 0.25, "compute_unknown": False, "model": "fixture", "real": "fixture"},
    {"pr": 101, "ts": "2026-11-29T10:00:00", "end": False, "role": "audit", "secs": 60, "tok": 20,
     "usd": 3.0, "compute_usd": None, "compute_unknown": True, "model": "fixture", "real": "fixture"},
    {"pr": 102, "ts": "2026-11-29T10:00:00", "end": False, "role": "review", "secs": 60, "tok": 30,
     "usd": 1e308, "compute_usd": 1e308, "compute_unknown": False, "model": "fixture", "real": "fixture"},
]
pull_requests = [
    {"number": 100, "title": "Compute estimate #84", "state": "OPEN", "headRefName": "issue-84",
     "closingIssuesReferences": [{"number": 84}]},
    {"number": 101, "title": "Compute estimate #85", "state": "OPEN", "headRefName": "issue-85",
     "closingIssuesReferences": [{"number": 85}]},
    {"number": 102, "title": "Compute estimate #86", "state": "OPEN", "headRefName": "issue-86",
     "closingIssuesReferences": [{"number": 86}]},
]


def issue(number):
    return {"number": number, "title": f"Issue {number}", "state": "OPEN", "stateReason": "",
            "author": {"login": "fixture"}, "labels": [], "assignees": [], "updatedAt": "2026-11-29T10:00:00Z",
            "createdAt": "2026-11-29T09:00:00Z", "closedAt": None, "closedByPullRequestsReferences": [],
            "url": f"https://example.test/issues/{number}", "milestone": None, "body": "", "comments": []}


def gh_json(key, _ttl, _args, _fresh=False):
    if key == "spendidx":
        return pull_requests
    if key == "spendiss":
        return [{"number": 84, "title": "Issue 84", "state": "OPEN"},
                {"number": 85, "title": "Issue 85", "state": "OPEN"}]
    if key.startswith("issue:"):
        result = issue(int(key.split(":")[1]))
        board.gh_cache[key] = (time.time(), result)
        return result
    return []


board.gh_json = gh_json
board.issue_chain = lambda _number: None
board.CONF.compute_enabled = True
board.table_cache.update(at=0, data=None)

known = board.issue_detail(84)["budget_estimate"]
assert known == {"model_usd": 2.0, "compute_usd": 0.25, "total_usd": 2.25,
                 "model_unknown": False, "compute_unknown": 0}, known
unknown = board.issue_detail(85)["budget_estimate"]
assert unknown == {"model_usd": 3.0, "compute_usd": None, "total_usd": None,
                   "model_unknown": False, "compute_unknown": 1}, unknown
overflow = board.budget_estimate(86)
assert json.loads(json.dumps(overflow, allow_nan=False)) == {
    "model_usd": 1e308, "compute_usd": 1e308, "total_usd": None,
    "model_unknown": False, "compute_unknown": 0,
}, overflow

issue_page = (root / "chain/board/issues.html").read_text()
assert "Budget Estimate" in issue_page and "model" in issue_page and "compute" in issue_page
print("PASS issue budget estimate separates model and compute costs and preserves unknown totals")
