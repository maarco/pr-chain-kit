"""A cached FAIL is judged again when the PR title or body it was written for changed (#1288)."""
import atexit
import itertools
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import sys
import tempfile

import fixture_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="pr-chain-1288-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(TMP / "worktrees")
sys.dont_write_bytecode = True
source = ROOT / "bin/pr-chain"
loader = importlib.machinery.SourceFileLoader("prchain_issue_1288", str(source))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue_1288", loader))
sys.modules["prchain_issue_1288"] = pc
loader.exec_module(pc)

HEAD = "a" * 40
MAIN = "b" * 40
REQUIRED = ("ci/tests", "ci/standards-check")
ROLLUP = [
    {"__typename": "CheckRun", "name": "ci/tests", "status": "COMPLETED", "conclusion": "SUCCESS",
     "databaseId": 101, "detailsUrl": "https://example.invalid/actions/runs/9001/job/101"},
    {"__typename": "CheckRun", "name": "ci/standards-check", "status": "COMPLETED", "conclusion": "SUCCESS",
     "databaseId": 102, "detailsUrl": "https://example.invalid/actions/runs/9002/job/102"},
    {"__typename": "CheckRun", "name": "optional/lint", "status": "COMPLETED", "conclusion": "SKIPPED",
     "databaseId": 103, "detailsUrl": "https://example.invalid/actions/runs/9003/job/103"},
]
CHECK_CALLS = []


class ChecksClient:
    def checks(self, sha, max_age=15):
        CHECK_CALLS.append((sha, max_age))
        return ROLLUP


pc.kit.CHECKS = REQUIRED
pc.gh_client = ChecksClient
pc.DRY = False
pc.WORK.mkdir(parents=True, exist_ok=True)
TEXT = {"title": "fixture", "body": "one\r\ntwo\r\n"}
pc.pr_info = lambda _pr: {**TEXT, "state": "OPEN", "isCrossRepository": False, "headRefName": "topic",
                          "headRefOid": HEAD, "author": {"login": "owner"},
                          "files": [], "closingIssuesReferences": []}
pc.branch_head = lambda _info: HEAD
pc.fetch = lambda _info: MAIN
pc.needs_main = lambda _head, _main: False
pc.contains_main = lambda _head, _main: True
pc.make_wt = lambda wt, _head: pathlib.Path(wt).mkdir(parents=True, exist_ok=True)
pc.read_only_worktree_changed = lambda _wt, _head: False
pc.issues_text = lambda _info: "No linked issues."
pc.write_open_issues = lambda _directory: None
pc.drop_wt = lambda _wt: None
pc.ledger = lambda **_row: None
pc.self_changed = lambda _wt, _head: False

runs = []


def failing_review(_role, _model, _brief, _cwd, outdir, _pr):
    runs.append(1)
    pathlib.Path(outdir, "verdict.md").write_text(f"FAIL\nhead {HEAD}\nFindings:\n- P2 title:0 - wrong text - fix it\n")
    return {}


pc.run_agent = failing_review
ticks = itertools.count(int(pc.time.time()))
pc.time.time = lambda: next(ticks)  # each retired round folder is named by the second


def review_runs():
    before = len(runs)
    assert pc.review(1288, 1, "review", "reviewer", False)[0] == "FAIL"
    return len(runs) - before


assert review_runs() == 1
assert review_runs() == 0, "unchanged title and body must reuse the FAIL"
TEXT["title"] = "fix: corrected title"
assert review_runs() == 1, "a changed title must be judged again"
TEXT["body"] = "corrected body\n"
assert review_runs() == 1, "a changed body must be judged again"
assert review_runs() == 0
(pc.WORK / "prs" / "1288" / "r1-review" / "pr.md").unlink()
TEXT["title"] = "title after missing PR snapshot"
assert review_runs() == 1, "a missing PR snapshot must not reuse a FAIL"
(pc.WORK / "prs" / "1288" / "r1-review" / "brief.md").unlink()
TEXT["title"] = "title after missing brief snapshot"
assert review_runs() == 1, "a missing brief snapshot must not reuse a FAIL"
print("ok   a cached FAIL follows the title and body it judged")
