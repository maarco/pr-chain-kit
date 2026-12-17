"""A lost supervisor cannot let a replacement overlap its still-running agent."""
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
with tempfile.TemporaryDirectory(prefix='issue151-worker-') as raw:
    tmp = pathlib.Path(raw)
    events = shlex.quote(str(tmp / 'events'))
    agent = tmp / 'agent.sh'
    agent.write_text(f'#!/bin/sh\necho start >> {events}\nsleep 3\necho end >> {events}\n'
                     'echo \'{"type":"result","is_error":false,"subtype":"success"}\'\n')
    agent.chmod(0o755)
    controller = tmp / 'controller.py'
    controller.write_text('''import importlib.machinery, importlib.util, os, pathlib
src = pathlib.Path(os.environ['ROOT']) / 'bin/pr-chain'
loader = importlib.machinery.SourceFileLoader('pc151worker', str(src))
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
    first = subprocess.Popen([sys.executable, '-B', str(controller)], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(500):
            try:
                record = json.loads((tmp / 'run.json').read_text())
                if (tmp / 'events').exists() and record.get('status') == 'running':
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.01)
        else:
            raise AssertionError('agent did not start')
        os.kill(first.pid, signal.SIGKILL)
        first.wait(timeout=3)
        os.kill(record['agent_session']['pid'], signal.SIGKILL)
        second = subprocess.run([sys.executable, '-B', str(controller)], env=env,
                                capture_output=True, text=True, timeout=30, check=False)
        assert second.returncode == 0 and 'RECOVERED_RC=0' in second.stdout, second.stdout + second.stderr
        assert (tmp / 'events').read_text().splitlines() == ['start', 'end', 'start', 'end']
    finally:
        if first.poll() is None:
            first.kill()
            first.wait()
print('issue 151 supervisor loss: PASS')
