"""Legacy no-report failures explain their timed automatic retry."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
from unittest.mock import patch

import fixture_config

root = pathlib.Path(__file__).resolve().parents[2]
node = shutil.which("node")
if node is None:
    raise RuntimeError("node is required for the board retry rendering test")

with tempfile.TemporaryDirectory() as tmp:
    work = pathlib.Path(tmp)
    os.environ.update(
        PR_CHAIN_CONFIG=fixture_config.make(),
        KIT_WORK=str(work),
        PR_CHAIN_WT_ROOT=str(work / "wt"),
    )
    loader = importlib.machinery.SourceFileLoader(
        "board_issue_446_legacy_retry", str(root / "bin/pr-chain-board")
    )
    board = importlib.util.module_from_spec(
        importlib.util.spec_from_loader(loader.name, loader)
    )
    loader.exec_module(board)
    board.WORK = work
    chain = board._chain_mod()
    chain.WORK = work
    now = time.time()
    updated = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now))
    state = {
        "status": "BUILD-FAILED",
        "why": "builder said: NO-REPORT",
        "updated": updated,
    }
    state_path = work / "issues" / "77" / "STATE.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(json.dumps(state))
    history = [
        (77, {"secs": 30}, {"status": "BUILD-FAILED", "why": state["why"]})
    ]
    with patch.object(chain, "build_history", return_value=history):
        retry = board.issue_chain(77)["retry"]
    assert retry.get("auto_retry") is True, retry
    assert 890 <= retry["cooldown_seconds"] <= 900, retry
    migrated = chain.migrate_build_failure(77, state, history)
    assert migrated["status"] == "BUILD-ERROR", migrated
    with patch.object(chain, "build_history", return_value=history):
        migrated_retry = board.issue_chain(77)["retry"]
    assert migrated_retry.get("auto_retry") is True, migrated_retry
    assert 890 <= migrated_retry["cooldown_seconds"] <= 900, migrated_retry
    subprocess.run(
        [node, str(pathlib.Path(__file__).with_suffix(".mjs"))], check=True
    )

print("PASS: legacy no-report retry policy and detail guidance")
