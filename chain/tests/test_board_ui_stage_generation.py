"""A live shared UI review stage remains visible on the board."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import tempfile
import time
from types import SimpleNamespace

import fixture_config  # noqa: E402,I001

ROOT = pathlib.Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def unavailable_cwds(*_args, **_kwargs):
    raise RuntimeError("process working folders unavailable")


with tempfile.TemporaryDirectory(prefix="board-ui-generation--") as temp:
    work = pathlib.Path(temp)
    os.environ["KIT_WORK"] = str(work)
    os.environ["PR_CHAIN_WT_ROOT"] = str(work / "worktrees")
    pc = load("board_ui_generation_pr_chain", ROOT / "bin/pr-chain")
    pc.WORK = work
    pc.SHARED_OWNER = SimpleNamespace(kind="pr", number=123, generation="ui-generation")
    pc.DRY = False
    pc.UI_STACK = ""
    pc.pr_info = lambda _pr: {"files": []}
    pc.fetch = lambda _info: "main-head"
    pc.public_pr_body = lambda _info: "PR body"
    pc.issues_text = lambda _info: "Issues"
    pc.wt_for = lambda directory: directory / "wt"
    pc.make_wt = lambda *_args: None
    pc.drop_wt = lambda *_args, **_kwargs: None
    pc.clean_stack = lambda *_args: None

    (work / "active-runs").mkdir()
    (work / "logs").mkdir()
    started = time.time()
    board = load("board_ui_generation_board", ROOT / "bin/pr-chain-board")
    board.WORK = work
    board.LOGS = [work / "logs/loop.log"]
    board.refresh_pick = lambda: None
    board.ledger_rows = list
    board.spend = lambda *_args: {"today": 0, "today_usd": 0, "today_runs": 0, "today_missing": 0,
                                  "by_end": {}, "by_end_usd": {}, "cur": 0, "cur_usd": 0, "cur_runs": []}
    board.alive = lambda _pid: True
    board.procs.proc_cwds = unavailable_cwds
    board.subprocess.run = lambda *args, **_kwargs: subprocess.CompletedProcess(args[0], 1, stdout="")
    board.github.paused_until = lambda: None
    board.shared_activity.process_start = lambda _pid: "ui-process-start"
    (work / "active-runs/ui.json").write_text(json.dumps({
        "kind": "pr", "number": 123, "started": started, "node": "ui-review",
        "generation": "ui-generation", "log_offset": 0, "host": board.shared_activity.host_session(),
        "pid": os.getpid(), "process_start": "ui-process-start",
    }))

    result, _, _ = pc.ui_review(123, 1, "head", SimpleNamespace(ui_model="fixture", no_post=True))
    assert result == "STACK-DOWN", result
    state = board.state()
    assert state["current"]["step"] == "UI Review", state
    assert state["current"]["agent"]["dir"] == "r1-ui", state["current"]["agent"]
print("PASS shared UI review stage is visible before its first transcript")
