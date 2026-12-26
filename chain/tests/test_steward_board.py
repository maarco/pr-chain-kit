"""Steward report rows are visible in an issue timeline before a build starts."""
import atexit
import importlib.machinery
import importlib.util
import json
import os
import tempfile
from pathlib import Path

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
_WORK_TEMP = tempfile.TemporaryDirectory(prefix="steward-board--")
WORK = Path(_WORK_TEMP.name)
atexit.register(_WORK_TEMP.cleanup)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board", str(ROOT / "bin" / "pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", loader))
loader.exec_module(board)
board.WORK = WORK
board.gh_json = lambda *_args: {"closedByPullRequestsReferences": []}
board.issue_chain = lambda _number: None

row = {
    "ts": "2026-12-18T11:00:00+00:00",
    "stage": "steward",
    "job": "type_labels",
    "pr": "i21",
    "issue": 21,
    "role": "steward",
    "status": "report",
    "label": "bug",
}
(WORK / "ledger.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
view = board.runs_view("issue", 21)
assert not view["groups"], "the fixture must not have an issue build"
assert any(event[1] == "ledger" and "steward" in event[2] for event in view["timeline"]), view
print("steward board timeline check passed")
