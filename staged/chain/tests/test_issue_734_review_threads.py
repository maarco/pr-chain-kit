"""Focused regression checks for required review-thread handling in #734."""
import copy
import importlib.machinery
import importlib.util
import os
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = Path("/tmp/pr-chain-worker-vichhsic/writable-0/probes/issue-734-test")
SCRATCH.mkdir(parents=True, exist_ok=True)
os.environ["TMPDIR"] = str(SCRATCH)
sys.path[:0] = [str(ROOT / "chain"), str(ROOT / "chain/tests")]
fixture_config = importlib.import_module("fixture_config")
shared_landing = importlib.import_module("shared_landing")

os.environ.update(
    PR_CHAIN_CONFIG=fixture_config.path(),
    KIT_WORK=str(SCRATCH / "work"),
    PR_CHAIN_WT_ROOT=str(SCRATCH / "worktrees"),
)
loader = importlib.machinery.SourceFileLoader("prchain_issue_734", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue_734", loader))
loader.exec_module(pc)


def test_classic_branch_protection_gates_landing():
    info = {"baseRefName": "main", "author": {"login": "author"}}
    thread = {
        "id": "PRRT_classic",
        "isResolved": False,
        "path": "src/a.py",
        "line": 1,
        "originalLine": 1,
        "comments": {
            "pageInfo": {"hasNextPage": False},
            "nodes": [{"body": "Review this line", "author": {"login": "scanner[bot]", "__typename": "Bot"}}],
        },
    }
    landing_calls = []
    pc.pr_info = lambda _pr: info
    pc.ledger = lambda **_kwargs: None
    pc.batch_pr_reason = lambda _pr: False
    pc.current_shared_owner = lambda: None
    shared_landing.worker_context = lambda *_args: "test"

    def api(*args):
        if args[:1] == ("api",) and "/rules/branches/" in args[1]:
            return []
        if args[:1] == ("api",) and args[1].endswith("/branches/main/protection"):
            return {"required_conversation_resolution": {"enabled": True}}
        if args[:2] == ("api", "graphql"):
            return {"data": {"repository": {"pullRequest": {"reviewThreads": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [thread],
            }}}}}
        raise AssertionError(f"unexpected GitHub call: {args}")

    def sh(*args, **_kwargs):
        landing_calls.append(args)
        return types.SimpleNamespace(returncode=1, stdout="", stderr="landing helper should not run")

    pc.gh_json = api
    pc.sh = sh
    result = pc.land(1, "a" * 40, "reviewer")
    assert result.startswith("LAND-FAILED: unresolved review comment") and not landing_calls, (
        f"classic protection did not gate landing: {result}; helper calls={len(landing_calls)}"
    )
    print("classic conversation resolution gates landing")


def test_all_bot_comments_are_paginated_before_resolution():
    import chain_steps

    comments = [
        {"body": f"automated note {index}", "author": {"login": "scanner[bot]", "__typename": "Bot"}}
        for index in range(101)
    ]
    thread = {
        "id": "PRRT_many",
        "isResolved": False,
        "path": "src/a.py",
        "line": 1,
        "originalLine": 1,
        "comments": {
            "pageInfo": {"hasNextPage": True, "endCursor": "comments-cursor-1"},
            "nodes": comments[:100],
        },
    }
    info = {"state": "OPEN", "isCrossRepository": False, "baseRefName": "main", "files": []}
    resolved = []
    pc.WORK = SCRATCH / "pagination-work"
    pc.CFG.land_mode = "batch"
    pc.DRY = False
    pc.pr_info = lambda _pr: info
    pc.branch_head = lambda _info: "a" * 40
    pc.conversation_resolution_required = lambda _branch: True
    pc.set_state = lambda *_args, **_kwargs: None
    pc.log = lambda _message: None
    pc.land = lambda *_args, **_kwargs: "APPROVED"

    def api(*args):
        query = next((arg[6:] for arg in args if arg.startswith("query=")), "")
        if "reviewThreads" in query:
            return {"data": {"repository": {"pullRequest": {"reviewThreads": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [copy.deepcopy(thread)],
            }}}}}
        return {"data": {"node": {"comments": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": comments[100:],
        }}}}

    def fix(pr, tag, _model, _seed, _head, _last_head):
        report = pc.WORK / "prs" / str(pr) / f"r{tag}-fix" / "fix-report.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("No code change needed.\nReview thread reply 1: All comments are automated.\nFIXED\n")
        return None, "fixer made no commit"

    pc.gh_json = api
    pc.fix = fix
    pc.reply_review_thread = lambda *_args: True
    pc.resolve_review_thread = lambda _pr, thread_id: resolved.append(thread_id)
    context = types.SimpleNamespace(
        pc=pc,
        pr=1,
        head="a" * 40,
        reviewer="reviewer",
        counts={"land_laps": 0},
        approved=None,
        a=types.SimpleNamespace(fix_model="fix", vision_ok=False),
    )
    outcome = chain_steps.land(context, {})
    assert outcome == "batch_ready" and resolved == ["PRRT_many"], (
        f"bot-only thread was not fully handled: outcome={outcome}, resolved={resolved}"
    )
    print("all bot comments are read before resolving the thread")


if __name__ == "__main__":
    test_classic_branch_protection_gates_landing()
    test_all_bot_comments_are_paginated_before_resolution()
