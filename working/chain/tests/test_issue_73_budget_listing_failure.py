"""A failed open-issue request must not look like a zero budget estimate."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORK = Path(tempfile.mkdtemp(prefix="issue-73-budget-listing-"))
os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(WORK))
loader = importlib.machinery.SourceFileLoader("board_listing_failure", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(bd)
bd.WORK = WORK
bd.spend_runs = list
bd.table_cache = {"at": 0, "data": None}
bd.CONF.budgets = {"enabled": True, "sizes": {}, "tags": {}, "overrides": {}}


def failed_issue_list(key, ttl, args, fresh=False):
    if key == "spend-budget-issues":
        raise RuntimeError("GitHub temporarily unavailable")
    return []


bd.gh_json = failed_issue_list
summary = bd.spend_table()["budget_summary"]
assert summary["available"] is False, summary
assert summary["open_issues"] is None, summary
assert summary["estimated_usd"] is None, summary
print("issue 73 budget listing failure: PASS")
