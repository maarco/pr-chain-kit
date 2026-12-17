"""A loop in another repository must not hide or block this repository's loop."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("board_local_loop", str(ROOT / "bin/pr-chain-board"))
spec = importlib.util.spec_from_loader(loader.name, loader)
board = importlib.util.module_from_spec(spec)
loader.exec_module(board)

with tempfile.TemporaryDirectory() as temp:
    work = Path(temp)
    rows = [(123, 1, "python -B /other/bin/pr-chain-loop")]
    spawned = []
    spend = {
        "today": 0, "today_usd": 0, "today_runs": 0, "today_missing": 0,
        "by_end": {}, "by_end_usd": {},
    }
    pgrep = subprocess.CompletedProcess(["pgrep"], 0, "123\n")
    with patch.object(board.config, "SHARED_CONFIG", {}), patch.multiple(
        board,
        WORK=work,
        ROOT=Path("/kit"),
        CONF=SimpleNamespace(slug="ours/repo"),
        pick_cache={"rows": [], "at": time.time()},
        refresh_pick=lambda: None,
        ledger_rows=list,
        log_lines=lambda *_: [],
        spend=lambda *_: spend,
        read_threads=lambda: 1,
        _procs=lambda: rows,
        github=SimpleNamespace(paused_until=lambda: None),
    ), patch.object(board.procs, "proc_cwds", return_value={123: "/other"}), patch.object(
        board.os, "getcwd", return_value="/ours",
    ), patch.object(board.subprocess, "run", return_value=pgrep), patch.object(
        board.subprocess,
        "Popen",
        side_effect=lambda *args, **kwargs: spawned.append((args, kwargs)),
    ):
        state = board.state()
        start = board.start_loop()
        actual = (state["loop_on"], state["loop_command"], start, len(spawned))
        expected = (False, "", (True, "loop started"), 1)
        assert actual == expected, (actual, expected)
        rows[:] = [(123, 1, "bash -c tail -f /ours/bin/pr-chain-loop")]
        with patch.object(board.procs, "proc_cwds", return_value={123: "/ours"}):
            state = board.state()
            start = board.start_loop()
            actual = (state["loop_on"], state["loop_command"], start, len(spawned))
            expected = (False, "", (True, "loop started"), 2)
            assert actual == expected, (actual, expected)
print("PASS local loop status and start ignore other repositories")
