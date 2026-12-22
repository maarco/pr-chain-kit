"""USD-only issue budgets should check dollar spend when token usage is absent."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix="issue-73-usd-budget-") as tmp:
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp)
    loader = importlib.machinery.SourceFileLoader("usd_only_budget", str(ROOT / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.WORK = Path(tmp)
    pc.CFG.budgets["enabled"] = True
    issue = Path(tmp) / "issues/73"
    issue.mkdir(parents=True)
    (issue / "STATE.json").write_text(json.dumps({"budget": {"usd": 10, "tokens": None}}))
    (Path(tmp) / "ledger.jsonl").write_text(json.dumps({"stage": "agent", "pr": "i73", "cost": 1.0}) + "\n")
    pc.die = lambda *args: None
    pc.issue_budget_check("i73", "review")
print("USD-only issue budget: PASS")
