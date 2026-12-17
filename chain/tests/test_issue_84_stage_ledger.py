"""Completed enabled agent stages persist their compute estimate inputs and unknown state."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parents[2]
tmp = pathlib.Path(tempfile.mkdtemp(prefix="issue-84-ledger-"))
work = tmp / "work"
cwd = work / "repo"
cwd.mkdir(parents=True)
os.environ.update(
    PR_CHAIN_CONFIG=fixture_config.path(),
    KIT_WORK=str(work),
    PR_CHAIN_WT_ROOT=str(tmp / "wt"),
)
loader = importlib.machinery.SourceFileLoader("prchain_issue_84_ledger", str(root / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue_84_ledger", loader))
loader.exec_module(pc)
rows = []
pc.ledger = lambda **row: rows.append(row)
pc.runner = lambda _model: ("stub", "stub")
pc.agent_cmd = lambda *_args, **_kwargs: [sys.executable, "-c", "pass"]
pc.CFG.compute_enabled = True
pc.CFG.compute_instance_type = "small"
pc.CFG.compute_storage_gb = 17
try:
    pc._run_agent("fix", None, cwd, cwd, cwd / "out", 84, tmp)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

row = next(row for row in rows if row.get("stage") == "agent")
assert row["instance_type"] == "small", row
assert isinstance(row["secs"], int) and row["secs"] >= 0, row
assert row["storage_gb"] == 17, row
assert row["compute_usd"] is None and row["compute_unknown"] is True, row
print("PASS enabled agent stages persist instance, duration, storage and unknown compute cost")
