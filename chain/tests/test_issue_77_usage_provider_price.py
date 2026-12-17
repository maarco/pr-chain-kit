"""Recorded provider prices calculate spend and unlisted models remain unknown."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import tempfile
import time
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="provider-usage--prc"))
os.environ.setdefault("PR_CHAIN_CONFIG", fixture_config.path())
os.environ.setdefault("KIT_WORK", str(TMP / "work"))
loader = importlib.machinery.SourceFileLoader("board77usage", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board77usage", loader))
loader.exec_module(bd)
bd.PROVIDERS_FILE = TMP / "providers.json"
bd.RATES_FILE = TMP / "rates.json"
bd.RATES_FILE.write_text(json.dumps({"_looked_up": date.today().isoformat()}))
bd.PROVIDERS_FILE.write_text(json.dumps({"demo": {"price_updated": date.today().isoformat(), "prices": {
    "sample-model": {"input": 2.0, "output": 8.0}}}}))
bd.table.update(at=time.time(), loaded=True, data={})
bd.codex_usage = lambda _text: {"input_tokens": 1_000_000, "cached_input_tokens": 0,
                                "cache_write_input_tokens": 0, "output_tokens": 1_000_000}
run = TMP / "prs" / "7" / "r1-review"
run.mkdir(parents=True)
(run / "err.txt").write_text("tokens used 2000000\n")
row = {"model": "codex:sample-model", "provider": "demo", "dir": str(run),
       "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}
assert bd.run_usage(row)[1] == 10.0
row["model"] = "codex:missing-model"
assert bd.run_usage(row)[1] is None
print("PASS")
