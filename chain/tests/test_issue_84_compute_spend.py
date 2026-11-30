"""Compute costs appear beside model costs in the spend report, with unknown prices preserved."""
import importlib.machinery
import importlib.util
import pathlib

root = pathlib.Path(__file__).resolve().parents[2]
loader = importlib.machinery.SourceFileLoader("board", str(root / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", loader))
loader.exec_module(board)

board.spend_runs = lambda: [
    {"pr": 100, "ts": "2026-11-29T10:00:00", "end": False, "tok": 10, "usd": 2.0,
     "compute_usd": 0.25, "compute_unknown": False, "model": "fixture", "real": "fixture"},
    {"pr": 101, "ts": "2026-11-29T10:00:00", "end": False, "tok": 20, "usd": 3.0,
     "compute_usd": None, "compute_unknown": True, "model": "fixture", "real": "fixture"},
]
board.gh_json = lambda *args, **kwargs: []
board.chain_state = lambda *args, **kwargs: {}
board.table_cache.update(at=0, data=None)
report = board.spend_table()

assert report["usd"] == 5.0, report
assert report["compute_usd"] == 0.25, report
assert report["compute_unknown"] == 1, report
assert report["prs"][0]["compute_usd"] == 0.25, report["prs"]
assert report["prs"][1]["compute_usd"] is None, report["prs"]
print("PASS compute totals, unknown prices and per-PR model/compute separation")
