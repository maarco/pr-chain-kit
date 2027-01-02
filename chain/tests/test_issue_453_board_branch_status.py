"""The open-issues board includes the matching branch's PR status."""
import fixture_config  # noqa: I001

import importlib.machinery
import importlib.util
import os
import pathlib
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix="issue453-board-") as tmp:
    os.environ.update(PR_CHAIN_CONFIG=str(fixture_config.path()), KIT_WORK=tmp)
    loader = importlib.machinery.SourceFileLoader("board_issue453_branch", str(ROOT / "bin/pr-chain-board"))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(board)

    issue = {
        "number": 453,
        "title": "Leftover issue branch whose PR merged",
        "state": "OPEN",
        "updatedAt": "2026-12-16T00:00:00Z",
        "createdAt": "2026-12-15T00:00:00Z",
        "labels": [{"name": "bug"}],
        "assignees": [],
    }
    long_branch = "fix/issue-453-" + "very-long-branch-name-" * 3
    summary = (
        f"{long_branch}: Merged PR #900 · Issue Open | "
        "fix/issue-453-second: Open PR #901 · Issue Open"
    )
    board.issue_rows = lambda _which: [issue]
    board.issue_pr_references = lambda _fresh=False, with_meta=False: ({}, None, False) if with_meta else {}
    board.issue_branch_statuses = lambda rows, _fresh=False, **_kwargs: {rows[0]["number"]: summary}
    board.tok_maps = lambda: ({}, {})
    board.usd_maps = lambda: ({}, {})
    result = board.issue_list("open")

    assert result["issues"][0]["state"] == "OPEN", result
    assert result["issues"][0]["branch_status"] == summary, result
    assert result["issues"][0]["branch_status_row"] == (
        "Merged PR #900 · Issue Open | Open PR #901 · Issue Open · "
        f"{long_branch} | fix/issue-453-second"
    ), result
print("issue branch board status: PASS")
