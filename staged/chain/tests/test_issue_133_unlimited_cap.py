"""An unlimited PR agent cap must not consult or depend on the ledger."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import math
import os
import tempfile
import types
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='issue133-unlimited-') as tmp:
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp,
                      PR_CHAIN_WT_ROOT=str(Path(tmp) / 'wt'))
    loader = importlib.machinery.SourceFileLoader('pc133unlimited', str(root / 'bin/pr-chain'))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    import chain_engine
    pc.DRY = False
    pc.LIM['max_agent_runs_per_pr'] = math.inf
    pc.LIM['daily_token_cap'] = math.inf
    pc.agent_run_count = lambda *_: (_ for _ in ()).throw(AssertionError('unlimited cap read ledger'))
    pc._run_agent = lambda *a, **kw: 'launched'
    assert pc.run_agent('review', None, None, None, None, 1) == 'launched'
    pc.log = lambda *a: None
    flow = {'start': 'agent', 'nodes': {'agent': {'do': 'noop', 'kind': 'agent', 'next': {'ok': 'DONE'}}},
            'end_states': {'DONE': {'no_die': True}, 'NEEDS-PERSON': {}}}
    assert chain_engine.run(vars(pc), 1, types.SimpleNamespace(), flow=flow) == 'DONE'
print('issue 133 unlimited cap: PASS')
