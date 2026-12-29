"""Issue runs remain available when an issue has no local build brief."""
import importlib.machinery
import importlib.util
from pathlib import Path

import fixture_config
import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_issue_runs_without_local_build_brief(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PR_CHAIN_CONFIG", fixture_config.path())
    monkeypatch.setenv("KIT_WORK", str(tmp_path))
    loader = importlib.machinery.SourceFileLoader("board_issue_runs", str(ROOT / "bin" / "pr-chain-board"))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(board)
    board.WORK = tmp_path
    monkeypatch.setattr(board, "gh_json", lambda *_args, **_kwargs: {"closedByPullRequestsReferences": []})
    monkeypatch.setattr(board, "issue_chain", lambda _number: None)
    monkeypatch.setattr(board, "_timeline", lambda *_args, **_kwargs: [])

    assert board.runs_view("issue", 123) == {"groups": [], "timeline": []}


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
