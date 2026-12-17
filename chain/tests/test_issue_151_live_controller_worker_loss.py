"""A lost supervisor must not leave its running agent behind while the controller proceeds."""
import fixture_config  # noqa: E402,I001
import json
import os
import pathlib
import shlex
import signal
import subprocess
import sys
import tempfile
import time

root = pathlib.Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='issue151-live-') as raw:
    tmp = pathlib.Path(raw)
    agent = tmp / 'agent.sh'
    agent.write_text(f'#!/bin/sh\ntouch {shlex.quote(str(tmp / "ready"))}\nsleep 3\n'
                     f'touch {shlex.quote(str(tmp / "survived"))}\n')
    agent.chmod(0o755)
    controller = tmp / 'controller.py'
    controller.write_text('''import importlib.machinery, importlib.util, os, pathlib
src = pathlib.Path(os.environ['ROOT']) / 'bin/pr-chain'
loader = importlib.machinery.SourceFileLoader('pc151live', str(src))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader)); loader.exec_module(pc)
pc.CFG.recover_runs = True
pc.agent_cmd = lambda *a, **kw: [os.environ['AGENT']]
out = pathlib.Path(os.environ['OUTDIR'])
result = pc.run_agent('build', 'codex:test', pathlib.Path('/dev/null'), out, out, '151')
print('RECOVERED_RC=' + str(result['rc']), flush=True)
''')
    env = dict(os.environ, ROOT=str(root), AGENT=str(agent), OUTDIR=str(tmp),
               PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(tmp / 'work'),
               PR_CHAIN_WT_ROOT=str(tmp / 'wt'))
    (tmp / 'work').mkdir()
    proc = subprocess.Popen([sys.executable, '-B', str(controller)], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    group = None
    try:
        for _ in range(500):
            try:
                record = json.loads((tmp / 'run.json').read_text())
                if (tmp / 'ready').exists() and record.get('status') == 'running':
                    group = record['agent_session']['pid']
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.01)
        if group is None:
            raise AssertionError('agent did not start')
        os.kill(group, signal.SIGKILL)
        stdout, stderr = proc.communicate(timeout=15)
        assert proc.returncode == 0 and 'RECOVERED_RC=0' not in stdout, stdout + stderr
        time.sleep(3.5)
        assert not (tmp / 'survived').exists(), 'agent continued after its supervisor failed'
    finally:
        if group is not None:
            try:
                os.killpg(group, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if proc.poll() is None:
            proc.kill()
            proc.wait()
print('issue 151 live controller supervisor loss: PASS')
