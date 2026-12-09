"""Missing token usage must remain unknown in issue budget comparisons."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="unknown-token-budget--"))
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board_unknown_tokens", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_unknown_tokens", loader))
loader.exec_module(board)
board.WORK = WORK
board.rates = lambda: {}
board.run_usage = lambda row: (None, 1.0, "")
board.gh_json = lambda key, *args: ([{"number": 73, "title": "Issue", "state": "OPEN"}]
                                   if key == "spendiss" else [])
board.chain_state = lambda number: {}
issue_state = WORK / "issues/73/STATE.json"
issue_state.parent.mkdir(parents=True)
issue_state.write_text(json.dumps({"budget": {"size": "small", "kind": "estimate", "usd": 2, "tokens": 100000}}))
(WORK / "ledger.jsonl").write_text(json.dumps({
    "pr": "i73", "stage": "agent", "role": "build", "ts": "2026-12-07T10:00:00"
}) + "\n")
board.table_cache = {"at": 0, "data": None}
issue = board.spend_table()["issues"][0]
assert issue.get("actual_tokens", issue["tok"]) is None, issue.get("actual_tokens", issue["tok"])
print("unknown issue token budget display: PASS")
