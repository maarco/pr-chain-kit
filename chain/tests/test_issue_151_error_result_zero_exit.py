"""A CLI error result remains a failed stage even when the process exits zero."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='issue151-error-zero-') as raw:
    tmp = Path(raw)
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(tmp / 'work'),
                      PR_CHAIN_WT_ROOT=str(tmp / 'wt'))
    loader = importlib.machinery.SourceFileLoader('pc151errorzero', str(root / 'bin/pr-chain'))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.CFG.recover_runs = True
    (tmp / 'work').mkdir()
    agent = tmp / 'agent.sh'
    agent.write_text('#!/bin/sh\necho \'{"type":"result","is_error":true,"subtype":"error_during_execution"}\'\nexit 0\n')
    agent.chmod(0o755)
    pc.agent_cmd = lambda *a, **kw: [str(agent)]
    result = pc.run_agent('build', 'codex:test', Path('/dev/null'), tmp, tmp, '151')
    assert result['rc'] != 0, result
    record = json.loads((tmp / 'run.json').read_text())
    record['status'] = 'running'
    record.pop('rc')
    (tmp / 'run.json').write_text(json.dumps(record))
    action, recovered = pc.recovery.prepare(tmp, [str(agent)], tmp, tmp, owner_waited=False)
    assert action == 'complete' and recovered['rc'] != 0, (action, recovered)
print('issue 151 zero-exit error result: PASS')
