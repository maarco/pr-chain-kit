"""Spend totals stay JSON-safe when finite compute costs overflow an aggregate."""
import fixture_config
import importlib.machinery
import importlib.util
import json
import os
import pathlib

root = pathlib.Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("board", str(root / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", loader))
loader.exec_module(board)
board.CONF.compute_enabled = True


def row(pr, compute_usd):
    return {"pr": pr, "ts": f"{board.time.strftime('%Y-%m-%d')}T10:00:00", "end": False,
            "role": "review", "secs": 3600, "tok": 1, "usd": 0.0,
            "compute_usd": compute_usd, "compute_unknown": False,
            "model": "fixture", "real": "fixture"}


board.spend_runs = lambda: [row(100, 1e308), row(100, 1e308)]
board.gh_json = lambda *args, **kwargs: []
board.chain_state = lambda *args, **kwargs: {}
board.table_cache.update(at=0, data=None)
report = board.spend_table()
json.dumps(report, allow_nan=False)
assert report["prs"][0]["compute_usd"] is None, report["prs"]
assert report["prs"][0]["compute_usd_today"] is None, report["prs"]
assert report["compute_usd"] is None, report
assert report["compute_usd_today"] is None, report

board.spend_runs = lambda: [row(100, 1e308), row(101, 1e308)]
def gh_json(name, *args, **kwargs):
    if name == "spendidx":
        return [{"number": n, "title": "Fixes #84", "state": "open", "headRefName": "",
                 "closingIssuesReferences": []} for n in (100, 101)]
    return []
board.gh_json = gh_json
board.table_cache.update(at=0, data=None)
report = board.spend_table()
json.dumps(report, allow_nan=False)
assert report["issues"][0]["compute_usd"] is None, report["issues"]
assert report["compute_usd"] is None, report
assert board.budget_estimate(84)["total_usd"] is None, report["issues"]
print("PASS overflowed compute aggregates remain unknown and JSON compliant")
