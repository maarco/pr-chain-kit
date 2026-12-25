"""Review and fix briefs carry CI evidence for the exact pinned PR head."""
import atexit
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import sys
import tempfile

import fixture_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="pr-chain-697-ci-brief-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(TMP / "worktrees")
sys.dont_write_bytecode = True
source = ROOT / "bin/pr-chain"
loader = importlib.machinery.SourceFileLoader("prchain_issue_697", str(source))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue_697", loader))
sys.modules["prchain_issue_697"] = pc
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
pc.pr_info = lambda _pr: {"state": "OPEN", "isCrossRepository": False, "headRefName": "topic",
                          "headRefOid": HEAD, "title": "fixture", "body": "", "author": {"login": "owner"},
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

briefs = {}


def capture_review(_role, _model, brief_path, _cwd, outdir, _pr):
    briefs["review"] = pathlib.Path(brief_path).read_text()
    pathlib.Path(outdir, "verdict.md").write_text(f"PASS\nhead {HEAD}\nFindings:\nnone\n")
    return {}


pc.run_agent = capture_review
result = pc.review(697, 1, "review", "reviewer", False)
assert result[0] == "PASS", result

verdict_path = TMP / "verdict.md"
verdict_path.write_text(f"FAIL\nhead {HEAD}\nFindings:\n- P1 ci:0 - check failed - changed runner\n")


class StopAfterBrief(RuntimeError):
    pass


def capture_fix(_role, _model, brief_path, _cwd, _outdir, _pr):
    briefs["fix"] = pathlib.Path(brief_path).read_text()
    raise StopAfterBrief


pc.run_agent = capture_fix
try:
    pc.fix(697, 1, "fixer", verdict_path, HEAD, None)
except StopAfterBrief:
    pass
else:
    raise AssertionError("fix brief capture did not stop after rendering")

failures = []


def check(name, predicate):
    if predicate:
        print(f"ok   {name}")
    else:
        print(f"FAIL {name}")
        failures.append(name)


def has_ci_evidence(text):
    return all(
        token in text
        for token in (
            "Required checks",
            "ci/tests",
            "ci/standards-check",
            "optional/lint",
            "SUCCESS",
            "SKIPPED",
            "101",
            "102",
            "103",
            "9001",
            "9002",
            "9003",
        )
    )


check("review brief includes required checks, job results, and run IDs", has_ci_evidence(briefs["review"]))
check("fix brief includes required checks, job results, and run IDs", has_ci_evidence(briefs["fix"]))
check("CI was read for the reviewed head", bool(CHECK_CALLS) and all(call == (HEAD, 0) for call in CHECK_CALLS))

saved_rollup = list(ROLLUP)
ROLLUP.clear()
missing = pc.ci_evidence(HEAD)
check("missing CI jobs are reported as missing required evidence",
      all(f"`{name}` (required): status `MISSING`, result `NO RESULT`" in missing for name in REQUIRED)
      and "No CI jobs or commit statuses" in missing)
ROLLUP.extend(saved_rollup)

if failures:
    raise SystemExit(1)
print("issue 697 CI brief evidence: ok")
