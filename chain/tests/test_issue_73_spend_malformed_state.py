"""Malformed issue budget state must not break Spend reporting."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="issue-73-spend-state-"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board", str(ROOT / "bin/pr-chain-board"))
spec = importlib.util.spec_from_loader("board", loader)
board = importlib.util.module_from_spec(spec)
loader.exec_module(board)
board.WORK = WORK
board.CONF.budgets["enabled"] = True
(WORK / "issues/73").mkdir(parents=True)
(WORK / "issues/73/STATE.json").write_text("[]")
def no_spend_runs():
    return []


board.spend_runs = no_spend_runs


def fake_gh_json(key, *args, **kwargs):
    if key == "spendiss":
        return [{"number": 73, "title": "budgeted issue", "state": "OPEN"}]
    if key == "spend-budget-issues":
        return [{"number": 73, "title": "budgeted issue", "state": "OPEN", "body": ""}]
    return []


board.gh_json = fake_gh_json
data = board.spend_table()
assert data["issues"][0]["budget"]["kind"] == "estimate", data
print("malformed issue budget state: PASS")
