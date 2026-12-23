"""Focused regression checks for required review-thread handling in #734."""
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import sys
import types

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = Path("/tmp/pr-chain-worker-vichhsic/writable-0/probes/issue-734-test")
SCRATCH.mkdir(parents=True, exist_ok=True)
os.environ["TMPDIR"] = str(SCRATCH)
sys.path[:0] = [str(ROOT / "chain"), str(ROOT / "chain/tests")]
import fixture_config  # noqa: E402
import shared_landing  # noqa: E402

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


if __name__ == "__main__":
    test_classic_branch_protection_gates_landing()
