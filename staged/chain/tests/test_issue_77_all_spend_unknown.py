"""Unknown run cost stays unknown in loop and in-flight spend totals."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
os.environ.setdefault("PR_CHAIN_CONFIG", fixture_config.path())
os.environ.setdefault("KIT_WORK", "/tmp/provider-all-spend-test")
loader = importlib.machinery.SourceFileLoader("board77allspend", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board77allspend", loader))
loader.exec_module(bd)
today = time.strftime("%Y-%m-%d")
bd.spend_runs = lambda: [{"end": False, "pr": 7, "ts": today + "T12:00:00", "tok": 8, "usd": None,
                          "role": "review", "model": "fake", "real": ""}]
result = bd.spend(cur=7, started="")
assert result["today_usd"] is None
assert result["cur_usd"] is None
print("PASS")
