"""A shell mentioning pr-chain-loop is not the loop itself."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

root = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("board_loop_identity", str(root / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(board)
watcher = "bash -c tail -f /tmp/bin/pr-chain-loop"
with patch.object(board, "_procs", return_value=[(42, 1, watcher)]), patch.object(
    board, "CONF", SimpleNamespace(slug="example/repo")
), patch.object(board.os, "getcwd", return_value="/ours"), patch.object(
    board.procs, "proc_cwds", return_value={42: "/ours"}
):
    assert board.running_chains()[2] == "", "a shell watcher is not a running loop"
print("board loop process identity: PASS")
