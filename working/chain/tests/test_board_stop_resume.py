"""The board can clear a stop request while its loop is still running."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("board_stop_resume", str(ROOT / "bin/pr-chain-board"))
spec = importlib.util.spec_from_loader(loader.name, loader)
board = importlib.util.module_from_spec(spec)
loader.exec_module(board)

with tempfile.TemporaryDirectory() as temp:
    work = Path(temp)
    stop = work / "STOP"
    stop.touch()
    rows = [(123, 1, "python -B /ours/bin/pr-chain-loop")]
    with patch.multiple(board, WORK=work, ROOT=Path("/ours"), _procs=lambda: rows), \
         patch.object(board.procs, "proc_cwds", return_value={123: "/ours"}), \
         patch.object(board.os, "getcwd", return_value="/ours"), \
         patch.object(board.subprocess, "Popen") as popen:
        result = board.start_loop()
        assert not stop.exists(), "Resume Loop must clear STOP while the loop is running"
        assert result[0] and "loop already running" in result[1], result
        assert popen.call_count == 0, "resuming must not start a second loop"

print("PASS running loop clears STOP without starting another loop")
