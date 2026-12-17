"""Board HTTP controls drive the real supervised runner with disposable fake agents."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / 'chain'))
from agent_registry import AgentRegistry

if sys.platform != 'linux' or not Path('/sys/fs/cgroup/cgroup.controllers').is_file():
    print('SKIP: user systemd scopes require Linux and cgroup v2')
    raise SystemExit(0)
try:
    probe = subprocess.run(['systemctl', '--user', 'show-environment'], capture_output=True, timeout=5, check=False)
except (OSError, subprocess.TimeoutExpired):
    probe = None
if probe is None or probe.returncode:
    print('SKIP: user systemd is unavailable')
    raise SystemExit(0)

agent = '''import json,pathlib,subprocess,sys,time
cli=json.loads(sys.argv[1]);out=pathlib.Path(sys.argv[2]);mode=sys.argv[3]
while True:
    if mode == "ignore": time.sleep(.1); continue
    request=json.loads(subprocess.run(cli+["poll"],capture_output=True,text=True,check=True).stdout)
    if request and request["status"] == "queued" and request["action"] != "stop":
        subprocess.run(cli+["ack",request["id"]],check=True)
        if request["action"] == "message": (out/"received.txt").write_text(request["message"])
        if request["action"] == "save" and mode != "nohandoff": (out/"control-handoff.md").write_text("Saved fake work")
        subprocess.run(cli+["complete",request["id"]],check=True)
    time.sleep(.05)
'''
with tempfile.TemporaryDirectory(prefix='control-full-flow-') as tmp:
    work = Path(tmp)
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp)
    def load(name, path):
        loader = importlib.machinery.SourceFileLoader(name, str(path))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(module)
        return module
    pc = load('control_full_runner', root / 'bin/pr-chain')
    board = load('control_full_board', root / 'bin/pr-chain-board')
    pc.WORK = board.WORK = work
    pc.CLAIMS = work / 'claims'
    pc.LEDGER = work / 'ledger.jsonl'
    pc.CFG.supervised_controls = True
    pc.DRY = False
    pc.READ_ONLY_AGENT_ROLES = set()
    pc.AGENT_TIMEOUT = 60
    pc.runner = lambda model: ('fake', 'fake')
    pc.stage_tmp_env = lambda cwd, env, fresh: env
    pc.config.stage_env = lambda **kwargs: os.environ.copy()
    pc.cfg_snapshot = dict
    pc.cfg_damage = lambda before, after: (False, [])
    mode = ['respond']
    def command(model, prompt, brief):
        match = re.search(r'`([^`]+) poll`', prompt)
        assert match, prompt
        return [sys.executable, '-c', agent, json.dumps(shlex.split(match.group(1))), str(Path(brief).parent), mode[0]]
    pc.agent_cmd = command
    server = board.BoardHTTPServer(('127.0.0.1', 0), board.H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    def post(payload, origin=None):
        headers = {'Content-Type': 'application/json', 'Origin': origin or base}
        request = urllib.request.Request(base + '/api/pr/42/control', data=json.dumps(payload).encode(), headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.load(exc)
            except ValueError:
                return exc.code, {}
    def status(run, request):
        with urllib.request.urlopen(base + f'/api/pr/42/control/{run}/{request}', timeout=5) as response:
            return json.load(response)
    def wait_for(run, request, target):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            value = status(run, request)
            if value.get('status') in target:
                return value
            time.sleep(.05)
        raise AssertionError(status(run, request))
    registry = AgentRegistry(work)
    try:
        for index, selected in enumerate(('respond', 'ignore', 'nohandoff'), 1):
            mode[0] = selected
            assert pc.claim(42)
            outdir = work / f'prs/42/r{index}-fix'
            outdir.mkdir(parents=True)
            (outdir / 'brief.md').write_text('Fake task')
            result = []
            def invoke(result=result, outdir=outdir):
                try:
                    result.append(pc._run_agent('fix', 'fake', outdir / 'brief.md', work, outdir, 42, None))
                except BaseException as exc:  # noqa: BLE001 - propagate the stop signal from the worker
                    result.append(exc)
            thread = threading.Thread(target=invoke)
            thread.start()
            deadline = time.monotonic() + 10
            registration = None
            while not registration and thread.is_alive() and time.monotonic() < deadline:
                registration = registry.current(42)
                time.sleep(.05)
            try:
                assert registration, result
                run = registration['run']
                assert post({'run': run, 'action': 'stop', 'confirmed': True}, origin='https://evil.invalid')[0] == 403
                assert post({'run': run, 'action': 'stop'})[0] == 400
                if selected == 'respond':
                    code, msg = post({'run': run, 'action': 'message', 'message': 'Please update the tests'})
                    assert code == 200
                    assert wait_for(run, msg['id'], {'completed'})['status'] == 'completed'
                    assert (outdir / 'received.txt').read_text() == 'Please update the tests'
                code, saved = post({'run': run, 'action': 'save'})
                assert code == 200
                if selected == 'respond':
                    assert wait_for(run, saved['id'], {'completed'})['status'] == 'completed'
                    assert (outdir / 'control-handoff.md').read_text() == 'Saved fake work'
                else:
                    if selected == 'nohandoff':
                        assert wait_for(run, saved['id'], {'failed'})['status'] == 'failed'
                    else:
                        time.sleep(.3)
                        assert status(run, saved['id'])['status'] == 'queued'
                    code, stopped = post({'run': run, 'action': 'stop', 'confirmed': True})
                    assert code == 200 and wait_for(run, stopped['id'], {'completed'})['status'] == 'completed'
                    if selected == 'ignore':
                        assert status(run, saved['id'])['status'] == 'superseded'
                thread.join(15)
                assert not thread.is_alive() and isinstance(result[0], pc.AgentStopped), result
                assert registry.current(42) is None and not (pc.CLAIMS / '42/control-hold.json').exists()
                assert post({'run': run, 'action': 'stop', 'confirmed': True})[0] == 400
            finally:
                if thread.is_alive() and registration:
                    try:
                        post({'run': registration['run'], 'action': 'stop', 'confirmed': True})
                    except Exception as exc:  # noqa: BLE001 - clean up a disposable fake agent
                        print(f'cleanup request failed: {exc}')
                    thread.join(15)
                pc.release(42)
        rows = [json.loads(line) for line in (work / 'ledger.jsonl').read_text().splitlines()]
        assert any(row.get('stage') == 'agent-control-request' and row.get('actor') == 'board' for row in rows)
        assert any(row.get('stage') == 'agent-control-result' and row.get('status') == 'completed' for row in rows)
    finally:
        server.shutdown()
        server.server_close()
print('board and controlled runner full flow: PASS')
