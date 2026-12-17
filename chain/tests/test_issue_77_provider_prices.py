"""Provider-specific prices drive rates only while their table is current."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import tempfile
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="provider-prices--prc"))
os.environ.setdefault("PR_CHAIN_CONFIG", fixture_config.path())
os.environ.setdefault("KIT_WORK", str(TMP / "work"))
loader = importlib.machinery.SourceFileLoader("board77prices", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board77prices", loader))
loader.exec_module(bd)
bd.PROVIDERS_FILE = TMP / "providers.json"
bd.RATES_FILE = TMP / "rates.json"
bd.RATES_FILE.write_text(json.dumps({"_looked_up": date.today().isoformat()}))
provider = {"price_updated": date.today().isoformat(), "prices": {
    "sample-model": {"input": 2.0, "cached_input": 0.5, "cache_write": 3.0, "output": 8.0}}}
bd.PROVIDERS_FILE.write_text(json.dumps({"demo": provider}))
rate, configured = bd.provider_rate("demo", "codex:sample-model")
assert configured and rate == {"input": 2.0, "cached_input": 0.5, "cache_write": 3.0, "output": 8.0}
rate, configured = bd.provider_rate("demo", "unlisted-model")
assert configured and rate is None
provider["price_updated"] = "2020-01-01"
bd.PROVIDERS_FILE.write_text(json.dumps({"demo": provider}))
rate, configured = bd.provider_rate("demo", "sample-model")
assert configured and rate is None
print("PASS")
