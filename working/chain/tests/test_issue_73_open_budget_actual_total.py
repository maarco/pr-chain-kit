"""An issue with no runs contributes zero, not unknown, to project actual spend."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORK = Path(tempfile.mkdtemp(prefix="issue-73-open-budget-total-"))
os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(WORK))
loader = importlib.machinery.SourceFileLoader("board_open_budget_total", str(ROOT / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(board)
board.WORK = WORK
board.spend_runs = lambda: [{
    "end": False, "pr": "i74", "tok": 10, "usd": 0.5,
    "ts": "2026-12-09T10:00:00", "model": "test",
}]
board.chain_state = lambda number: {}
board.CONF.budgets = {"enabled": True, "sizes": {}, "tags": {}, "overrides": {}}
issues = [
    {"number": 73, "title": "not started", "state": "OPEN"},
    {"number": 74, "title": "spent", "state": "OPEN"},
]
board.gh_json = lambda key, *args, **kwargs: issues if key in ("spendiss", "spend-budget-issues") else []
board.table_cache = {"at": 0, "data": None}
summary = board.spend_table()["budget_summary"]
assert summary["actual_usd"] == 0.5, summary
print("open issue budget actual total: PASS")
