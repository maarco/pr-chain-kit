"""A dry-run preview must not park a PR when the agent cap has been reached."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
import types
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='issue133-dry-cap-') as tmp:
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp,
                      PR_CHAIN_WT_ROOT=str(Path(tmp) / 'wt'))
    loader = importlib.machinery.SourceFileLoader('prchain_issue133_dry', str(root / 'bin/pr-chain'))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    import chain_engine
    pc.DRY = True
    pc.LIM['max_agent_runs_per_pr'] = 2
    pc.agent_run_count = lambda pr: 2
    pc.repeated_findings = lambda pr: []
    pc.log = lambda *a: None
    pc.die = lambda *a: (_ for _ in ()).throw(AssertionError('dry run parked PR'))
    flow = {'start': 'agent', 'nodes': {'agent': {'do': 'noop', 'kind': 'agent', 'next': {'ok': 'DONE'}}},
            'end_states': {'DONE': {'no_die': True}, 'NEEDS-PERSON': {}}}
    assert chain_engine.run(vars(pc), 1, types.SimpleNamespace(), flow=flow) == 'DONE'
print('issue 133 dry-run cap: PASS')
