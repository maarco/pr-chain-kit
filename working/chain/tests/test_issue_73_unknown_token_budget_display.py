"""Missing token usage must remain unknown in issue budget comparisons."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="unknown-token-budget--"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board_unknown_tokens", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_unknown_tokens", loader))
loader.exec_module(board)
board.WORK = WORK


def rates():
    return {}


def run_usage(row):
    return None, 1.0, ""


def gh_json(key, *args):
    return [{"number": 73, "title": "Issue", "state": "OPEN"}] if key == "spendiss" else []


def chain_state(number):
    return {}


board.rates = rates
board.run_usage = run_usage
board.gh_json = gh_json
board.chain_state = chain_state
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
