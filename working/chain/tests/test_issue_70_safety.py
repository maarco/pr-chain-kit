"""Issue #70: bound and serialize chain agent work; tests use child processes and files only."""
import fixture_config  # noqa: E402,I001
import atexit
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="issue70-safety--"))
atexit.register(shutil.rmtree, TMP, True)


os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(TMP / "work"),
                  PR_CHAIN_WT_ROOT=str(TMP / "wt"))
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "chain"))
loader = importlib.machinery.SourceFileLoader("prchain_issue70", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue70", loader))
loader.exec_module(pc)
pc.WORK.mkdir(parents=True, exist_ok=True)

# The kit default must be bounded; -1 is unlimited and defeats cleanup on a hung agent.
assert pc.LIM["agent_timeout_minutes"] == 60, pc.LIM["agent_timeout_minutes"]

# Daily cap is opt-in and fails closed if the ledger is unreadable or lacks token usage.
pc.LIM["daily_token_cap"] = 100
pc.LEDGER.write_text(json.dumps({"ts": pc.now(), "stage": "agent", "tokens": 80}) + "\n")
assert pc.daily_token_usage() == 80
assert pc.check_daily_token_cap() is True
pc.LEDGER.write_text(json.dumps({"ts": pc.now(), "stage": "agent", "tokens": 100}) + "\n")
try:
    pc.check_daily_token_cap()
except SystemExit as exc:
    assert "reached" in str(exc), exc
else:
    raise AssertionError("daily token cap did not refuse a run at the cap")
assert pc.result_tokens({"total_token_usage": {"input_tokens": 12, "output_tokens": 4}}) == 16
assert pc.result_tokens({"usage": {"input_tokens": 2, "output_tokens": 3,
                                    "cache_read_input_tokens": 900}}) == 905
pc.LEDGER.write_text("not json\n")
try:
    pc.check_daily_token_cap()
except SystemExit as exc:
    assert "usage" in str(exc).lower(), exc
else:
    raise AssertionError("daily token cap did not fail closed on an unreadable ledger")

print("PASS")
