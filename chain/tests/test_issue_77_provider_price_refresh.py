"""Editing provider prices refreshes already recorded spend estimates."""
import fixture_config  # noqa: E402,I001
import atexit
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import tempfile
import time
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="provider-refresh--prc"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
loader = importlib.machinery.SourceFileLoader("board77refresh", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board77refresh", loader))
loader.exec_module(bd)
bd.PROVIDERS_FILE = TMP / "providers.json"
bd.RATES_FILE = TMP / "rates.json"
bd.RATES_FILE.write_text(json.dumps({"_looked_up": date.today().isoformat()}))
bd.table.update(at=time.time(), loaded=True, data={})


def provider(price):
    return {"demo": {"price_updated": date.today().isoformat(), "prices": {
        "sample": {"input": price, "output": price}}}}


bd.PROVIDERS_FILE.write_text(json.dumps(provider(1)))
bd.codex_usage = lambda _text: {"input_tokens": 1_000_000, "cached_input_tokens": 0,
                                "cache_write_input_tokens": 0, "output_tokens": 1_000_000}
run = TMP / "prs" / "7" / "r1-review"
run.mkdir(parents=True)
(run / "err.txt").write_text("tokens used 2000000\n")
row = {"stage": "agent", "pr": 7, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
       "role": "review", "model": "codex:sample", "provider": "demo", "dir": str(run)}
bd.WORK.mkdir(parents=True)
(bd.WORK / "ledger.jsonl").write_text(json.dumps(row) + "\n")
assert bd.spend_runs()[0]["usd"] == 2.0
old_mtime = bd.PROVIDERS_FILE.stat().st_mtime_ns
bd.PROVIDERS_FILE.write_text(json.dumps(provider(5)))
os.utime(bd.PROVIDERS_FILE, ns=(old_mtime, old_mtime + 2_000_000_000))
assert bd.spend_runs()[0]["usd"] == 10.0
print("PASS")
