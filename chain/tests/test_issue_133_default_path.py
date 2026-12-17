"""The PR-wide cap and foreign-platform hold apply to the default engine."""
import importlib.machinery
import importlib.util
import os
import tempfile
import types
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='issue133-default-') as tmp:
    os.environ.update(PR_CHAIN_CONFIG=str(root / 'chain/tests/test-config/config.json'), KIT_WORK=tmp,
                      PR_CHAIN_WT_ROOT=str(Path(tmp) / 'wt'))
    os.environ.pop('PR_CHAIN_ENGINE', None)
    loader = importlib.machinery.SourceFileLoader('prchain_issue133_default', str(root / 'bin/pr-chain'))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.DRY = False
    pc.LIM['max_agent_runs_per_pr'] = 2
    pc.agent_run_count = lambda pr: 2
    pc.repeated_findings = lambda pr: ['repeated failure']
    pc.batch_pr_reason = lambda *_: None
    pc.pr_info = lambda _: {'headRefName': 'topic'}
    pc.die = lambda pr, status, why: (status, why)
    pc._run_chain_py = lambda pr, *_: pc.run_agent('review', None, None, None, None, pr)
    pc._run_agent = lambda *_: (_ for _ in ()).throw(AssertionError('agent launched beyond cap'))
    result = pc.run_chain(1, types.SimpleNamespace())
    assert result[0] == 'NEEDS-PERSON' and 'repeated failure' in result[1], result
print('issue 133 default-path cap: PASS')
with tempfile.TemporaryDirectory(prefix='issue133-platform-') as tmp:
    os.environ.update(PR_CHAIN_CONFIG=str(root / 'chain/tests/test-config/config.json'), KIT_WORK=tmp,
                      PR_CHAIN_WT_ROOT=str(Path(tmp) / 'wt'))
    loader = importlib.machinery.SourceFileLoader('prchain_issue133_platform', str(root / 'bin/pr-chain'))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.DRY = False
    pc.CHECKS = ('ci/tests',)
    info = {'state': 'OPEN', 'author': {'login': 'owner'}, 'files': [], 'headRefName': 'topic'}
    pc.OUR_AUTHORS = ['owner']
    pc.pr_info = lambda pr: info
    pc.branch_head = lambda _: 'a' * 40
    pc.claim = lambda pr: True
    pc.set_state = lambda *a, **kw: None
    pc.chain_label = lambda *a: None
    pc.log = lambda *a: None
    pc.ledger = lambda **kw: None
    pc.fold_or_red = lambda pr: True
    pc.ci_red = lambda *a: [{'name': 'ci/tests'}]
    pc.foreign_platform_ci_failures = lambda bad: ['tests (macOS)'] if bad else []
    pc.main_flake_rerun = lambda *a: False
    pc.ci_findings = lambda *a: (_ for _ in ()).throw(AssertionError('sent foreign CI to fixer'))
    pc.die = lambda pr, status, why: (status, why)
    result = pc.run_chain(1, types.SimpleNamespace(max_rounds=4, vision_ok=False))
    assert result[0] == 'NEEDS-PERSON' and 'macOS' in result[1], result
print('issue 133 default-path foreign CI: PASS')
