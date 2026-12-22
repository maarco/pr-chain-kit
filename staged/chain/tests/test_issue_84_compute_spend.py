"""Compute costs appear beside model costs in the spend report, with unknown prices preserved."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib

os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
root = pathlib.Path(__file__).resolve().parents[2]
loader = importlib.machinery.SourceFileLoader("board", str(root / "bin/pr-chain-board"))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", loader))
loader.exec_module(board)
board.spend_runs = lambda: [
    {"pr": 100, "ts": "2026-11-29T10:00:00", "end": False, "role": "review", "secs": 60, "tok": 10, "usd": 2.0,
     "compute_usd": 0.25, "compute_unknown": False, "model": "fixture", "real": "fixture"},
    {"pr": 101, "ts": "2026-11-29T10:00:00", "end": False, "role": "audit", "secs": 60, "tok": 20, "usd": 3.0,
     "compute_usd": None, "compute_unknown": True, "model": "fixture", "real": "fixture"},
]
board.gh_json = lambda *args, **kwargs: []
board.chain_state = lambda *args, **kwargs: {}
board.CONF.compute_enabled = True
board.table_cache.update(at=0, data=None)
report = board.spend_table()

assert report["usd"] == 5.0, report
assert report["compute_usd"] is None, report
assert report["compute_unknown"] == 1, report
assert report["compute_enabled"] is True, report
assert report["prs"][0]["compute_usd"] == 0.25, report["prs"]
assert report["prs"][1]["compute_usd"] is None, report["prs"]
assert report["prs"][0]["usd"] == 2.0 and report["prs"][1]["usd"] == 3.0, report["prs"]
assert report["prs"][0]["compute_stages"][0]["role"] == "review", report["prs"]
print("PASS compute totals, unknown prices and per-PR model/compute separation")

compute_loader = importlib.machinery.SourceFileLoader("compute", str(root / "chain/compute.py"))
compute = importlib.util.module_from_spec(importlib.util.spec_from_loader("compute", compute_loader))
compute_loader.exec_module(compute)
priced = compute.estimate("small", 60, 2, {"instances": {"small": {"hourly_usd": 1.2}},
                                            "storage_usd_per_gb_hour": 0.06})
assert priced == {"instance_usd": 0.02, "storage_usd": 0.002, "compute_usd": 0.022}, priced
unknown = compute.estimate("missing", 60, 2, {"instances": {}, "storage_usd_per_gb_hour": 0.06})
assert unknown["compute_usd"] is None, unknown
overflow = compute.estimate("large", 3600, 0, {"instances": {"large": {"hourly_usd": 1e308}},
                                               "storage_usd_per_gb_hour": 0})
assert overflow["compute_usd"] is None, overflow
