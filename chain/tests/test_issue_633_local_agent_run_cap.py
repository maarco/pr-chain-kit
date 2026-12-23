"""Local workflow runs still identify only the agent invocation that machine-failed (#633)."""
import importlib
import importlib.machinery
import importlib.util
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain/tests"))
fixture_config = importlib.import_module("fixture_config")

os.environ.update(
    PR_CHAIN_CONFIG=fixture_config.path(),
    KIT_WORK="/tmp/issue633-local-cap/work",
    PR_CHAIN_WT_ROOT="/tmp/issue633-local-cap/wt",
)
loader = importlib.machinery.SourceFileLoader("pc633_local_cap", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


def test_machine_failure_excludes_only_its_local_agent_attempt(tmp_path):
    pc.LEDGER = tmp_path / "ledger.jsonl"
    rows = [
        {"stage": "agent", "pr": 734, "role": "fix", "agent_attempt_id": "fix-1"},
        {"stage": "agent", "pr": 734, "role": "fix", "agent_attempt_id": "fix-2"},
        {
            "stage": "machine-failure",
            "pr": 734,
            "run_id": "local-run",
            "machine_stage": "fix",
            "agent_attempt_id": "fix-2",
            "status": "RECOVERY-RETRY",
        },
    ]
    pc.LEDGER.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert pc.agent_run_count(734) == 1
