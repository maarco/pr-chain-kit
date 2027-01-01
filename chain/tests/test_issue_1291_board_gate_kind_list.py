"""The PR list keeps human-gate types accurate (#1291)."""
from __future__ import annotations

import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]


def load_board(work_root: pathlib.Path):
    os.environ["PR_CHAIN_CONFIG"] = str(fixture_config.path())
    os.environ["KIT_WORK"] = str(work_root / "work")
    loader = importlib.machinery.SourceFileLoader(
        "board_issue_1291_test", str(ROOT / "bin/pr-chain-board")
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    board = importlib.util.module_from_spec(spec)
    loader.exec_module(board)
    board.WORK = work_root / "work"
    board.gh_cache.clear()
    board.pick_cache["rows"] = []
    board.tok_maps = lambda: ({}, {})
    board.usd_maps = lambda: ({}, {})
    board.lock_info = lambda _number: {}
    board.control_view = lambda _number: None
    board.gh_json = lambda key, _ttl, fetch, _fresh=False: (
        board.gh_cache.__setitem__(key, (time.time(), fetch())) or board.gh_cache[key][1]
    )
    return board


def run_test() -> None:
    with tempfile.TemporaryDirectory(prefix="board-issue-1291-") as tmp:
        board = load_board(pathlib.Path(tmp))
        board.pr_rows = lambda _which: [{
            "number": 42,
            "title": "dependency update",
            "author": {"login": "automation"},
            "headRefName": "deps/update",
            "headRefOid": "a" * 40,
            "isDraft": False,
            "state": "OPEN",
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "",
            "labels": [],
            "mergedAt": None,
            "closedAt": None,
            "updatedAt": "2027-01-01T00:00:00Z",
            "additions": 1,
            "deletions": 1,
            "changedFiles": 1,
            "statusCheckRollup": [],
        }]
        cases = (
            (
                {"gate_kind": "dependency", "dep_reason": "major version update"},
                "dependency",
                "major version update",
            ),
            ({"gate_kind": "ui", "why": "UI PR passed, screenshots posted"}, "ui", ""),
            ({}, "", ""),
        )
        for state_fields, expected_kind, expected_reason in cases:
            board.gh_cache.clear()
            board.chain_state = lambda _number, fields=state_fields: {
                "status": "AWAIT-HUMAN",
                **fields,
            }
            row = board.pr_list("open", fresh=True)["prs"][0]
            assert row["chain_gate_kind"] == expected_kind, row
            assert row["chain_dep_reason"] == expected_reason, row

        html = board.PRS_PAGE.read_text(encoding="utf-8")
        assert "Dependency Review" in html
        assert "Screenshot Review" in html
        assert "Gate type was not recorded" in html
        assert "open the pull request before approving" in html
        assert "chain_gate_kind" in html and "chain_dep_reason" in html


if __name__ == "__main__":
    run_test()
    print("issue 1291 board gate kind: PASS")
