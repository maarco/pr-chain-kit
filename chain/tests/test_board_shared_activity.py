"""The Board reads verified local runs, including across launcher processes."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("board_shared_activity", str(ROOT / "bin/pr-chain-board"))
spec = importlib.util.spec_from_loader(loader.name, loader)
board = importlib.util.module_from_spec(spec)
loader.exec_module(board)

child = """
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from shared_activity import Activity
work = Path(sys.argv[1])
with Activity(work) as activity:
    activity.update(SimpleNamespace(kind="pr", number=409, generation="review"), "review")
    print("ready", flush=True)
    sys.stdin.readline()
    os._exit(1)
"""

with tempfile.TemporaryDirectory() as temp:
    work = Path(temp)
    with subprocess.Popen(
        [sys.executable, "-c", child, temp], cwd=ROOT / "chain",
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as controller:
        assert controller.stdout.readline() == "ready\n"
        with patch.object(board.config, "SHARED_CONFIG", {}), patch.multiple(
            board, WORK=work, refresh_pick=lambda: None, ledger_rows=list,
            github=SimpleNamespace(paused_until=lambda: None),
        ):
            with board.shared_activity.Activity(work) as build:
                build.update(SimpleNamespace(kind="issue", number=34, generation="build"), "shared_build")
                state = board.state()
                assert state["live"] == [409]
                assert state["current"]["step"] == "Review"
                assert state["building_all"] == [34]
                controller.stdin.write("\n")
                controller.stdin.flush()
                assert controller.wait(timeout=5) == 1
                assert board.state()["current"] is None
                assert len(list((work / "active-runs").glob("*.json"))) == 2
            assert board.state()["building"] is None
            assert len(list((work / "active-runs").glob("*.json"))) == 1
print("ok  board shared activity, including controller death")

with tempfile.TemporaryDirectory() as temp:
    work = Path(temp)
    logs = work / "logs"
    logs.mkdir()
    run_log = logs / "run-409.log"
    run_log.write_text("previous invocation output\n")
    log_offset = run_log.stat().st_size
    with board.shared_activity.Activity(work) as activity:
        activity.update(SimpleNamespace(kind="pr", number=409, generation="current"), "review")
        record = json.loads(next((work / "active-runs").glob("*.json")).read_text())
        assert record["log_offset"] == log_offset, record
print("ok  shared activity records the current run log offset")

with tempfile.TemporaryDirectory() as temp:
    work = Path(temp)
    (work / "logs").mkdir()
    (work / "active-runs").mkdir()
    started = time.time()
    old_run = {
        "kind": "pr", "number": 123, "started": started, "node": "review",
        "host": board.shared_activity.host_session(), "pid": os.getpid(), "process_start": "old-process",
    }
    (work / "active-runs" / "old.json").write_text(json.dumps(old_run))
    stage = work / "prs" / "123" / "r1-review"
    stage.mkdir(parents=True)
    (stage / "brief.md").write_text("live review from the previous version")
    os.utime(stage, (started - 0.005, started - 0.005))
    with patch.multiple(
        board, WORK=work, refresh_pick=lambda: None, ledger_rows=list,
        spend=lambda *_args, **_kwargs: {"today": 0, "today_usd": 0, "today_runs": 0, "today_missing": 0,
                                         "by_end": {}, "by_end_usd": {}, "cur": 0, "cur_usd": 0, "cur_runs": []},
        alive=lambda _pid: True, _procs=lambda: [],
    ), patch.object(board.shared_activity, "process_start", return_value="old-process"), patch.object(
        board.github, "paused_until", return_value=None,
    ), patch.object(board.procs, "proc_cwds", side_effect=RuntimeError("process working folders unavailable")):
        state = board.state()
    assert state["current"]["agent"]["dir"] == "r1-review", state["current"]["agent"]
print("ok  old shared activity records keep their live stage visible")

rows = [
    (101, 1, "python /kit/bin/pr-chain-loop"),
    (102, 1, "python /kit/bin/pr-chain-loop"),
    (103, 1, "python /kit/bin/pr-chain auto --land --repo fixture/ours"),
    (104, 1, "python /kit/bin/pr-chain run 25 --repo fixture/other"),
]
with patch.object(board, "_procs", return_value=rows), patch.object(
    board, "CONF", SimpleNamespace(slug="fixture/ours"),
), patch.object(board.os, "getcwd", return_value="/ours"), patch.object(
    board.procs, "proc_cwds", return_value={101: "/ours", 102: "/other"},
):
    chains, _, loop_command = board.running_chains()
    assert [item["pid"] for item in chains] == [103]
    assert loop_command == rows[0][2]
print("ok  board process list uses the selected repository")
