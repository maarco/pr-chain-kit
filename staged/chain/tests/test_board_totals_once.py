"""The Board page shows repository issue and PR totals only in its shared title."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = tempfile.mkdtemp(prefix="board-totals--")
loader = importlib.machinery.SourceFileLoader("board", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", loader))
loader.exec_module(board)

prs = board.PAGE.split("function paintPrs()", 1)[1].split("function isBits", 1)[0]
issues = board.PAGE.split("function paintIs()", 1)[1].split("let batchS", 1)[0]
assert "r.length+' open'" not in prs, "Pull Requests section repeats the repository total"
assert "r.length+' open'" not in issues, "Issues section repeats the repository total"
assert "count(d.issues, 'Issue')" in board.REPO_JS.read_text(), "shared title must retain the issue total"
assert "count(d.prs, 'Pull Request')" in board.REPO_JS.read_text(), "shared title must retain the PR total"
print("PASS")
