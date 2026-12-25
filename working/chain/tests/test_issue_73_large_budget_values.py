"""Extremely large numeric values must hold the issue, not crash the chain."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='issue73-large-') as tmp:
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp)
    loader = importlib.machinery.SourceFileLoader('prchain_large_budget', str(root / 'bin/pr-chain'))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.WORK = Path(tmp)
    pc.CFG.budgets['enabled'] = True
    issue = Path(tmp) / 'issues/73'
    issue.mkdir(parents=True)
    (issue / 'STATE.json').write_text(json.dumps({'budget': {'usd': 10, 'tokens': None}}))
    (Path(tmp) / 'ledger.jsonl').write_text(json.dumps({'stage': 'agent', 'pr': 'i73', 'cost': 10**400}) + '\n')
    stopped = []
    pc.die = lambda pr, status, why: stopped.append((status, why))
    try:
        pc.issue_budget_check('i73', 'build')
    except pc.IssueBudgetStop:
        pass
    else:
        raise AssertionError('large spend must hold the issue')
    assert stopped and stopped[0][0] == 'NEEDS-PERSON', stopped
print('issue 73 large budget values: PASS')
