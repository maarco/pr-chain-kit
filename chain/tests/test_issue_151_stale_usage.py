"""A recreated agent must not inherit usage from an earlier attempt's log."""
import fixture_config  # noqa: E402,I001
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='issue151-usage-') as raw:
    tmp = Path(raw)
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(tmp / 'work'),
                      PR_CHAIN_WT_ROOT=str(tmp / 'wt'))
    loader = importlib.machinery.SourceFileLoader('pc151usage', str(root / 'bin/pr-chain'))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.CFG.recover_runs = True
    (tmp / 'work').mkdir()
    agent = tmp / 'agent.sh'
    agent.write_text('#!/bin/sh\nexit 1\n')
    agent.chmod(0o755)
    pc.agent_cmd = lambda *a, **kw: [str(agent)]
    (tmp / 'out.jsonl').write_text(json.dumps({'type': 'result', 'num_turns': 9,
                                             'total_cost_usd': 9, 'total_tokens': 100}) + '\n')
    (tmp / 'run.json').write_text(json.dumps({'status': 'starting',
        'template_version': hashlib.sha256(str(agent).encode()).hexdigest()}))
    result = pc.run_agent('build', 'codex:test', Path('/dev/null'), tmp, tmp, '151')
    assert result['rc'] == 1, result
    assert result['turns'] is None and result['cost'] is None and result['tokens'] is None, result
print('issue 151 recreated usage: PASS')
