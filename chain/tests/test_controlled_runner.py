"""The real runner preserves its claim until a supervised agent is stopped."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
import time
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
with tempfile.TemporaryDirectory(prefix='controlled-runner-') as tmp:
    work = Path(tmp)
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp)
    loader = importlib.machinery.SourceFileLoader('controlled_runner_test', str(root / 'bin/pr-chain'))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.WORK = work
    pc.CLAIMS = work / 'claims'
    pc.CFG.supervised_controls = True
    pc.DRY = False
    pc.READ_ONLY_AGENT_ROLES = set()
    pc.runner = lambda model: ('fake', 'fake')
    pc.agent_cmd = lambda *args, **kwargs: [sys.executable, '-c', 'import time; time.sleep(60)']
    pc.stage_tmp_env = lambda cwd, env, fresh: env
    pc.config.stage_env = lambda **kwargs: os.environ.copy()
    pc.cfg_snapshot = dict
    pc.cfg_damage = lambda before, after: (False, [])
    rows = []
    pc.ledger = lambda **row: rows.append(row)
    assert pc.claim(42)
    outdir = work / 'prs/42/r1-fix'
    outdir.mkdir(parents=True)
    (outdir / 'brief.md').write_text('Fake task')
    result = []
    def invoke():
        try:
            result.append(pc._run_agent('fix', 'fake', outdir / 'brief.md', work, outdir, 42, None))
        except BaseException as exc:  # noqa: BLE001 - inspect the stop signal from the thread
            result.append(exc)
    thread = threading.Thread(target=invoke)
    thread.start()
    registry = AgentRegistry(work)
    deadline = time.monotonic() + 10
    registration = None
    while registration is None and thread.is_alive() and time.monotonic() < deadline:
        registration = registry.current(42)
        time.sleep(.05)
    try:
        assert registration is not None, result
        assert 'Operator controls:' in (outdir / 'brief.md').read_text()
        request = registry.submit(42, registration['run'], 'stop')
        thread.join(15)
        assert not thread.is_alive() and isinstance(result[0], pc.AgentStopped), result
        from agent_mailbox import AgentMailbox
        mailbox = AgentMailbox(registration['mailbox'], registration['run'], create=False)
        assert mailbox.status(request['id'])['status'] == 'completed'
        assert registry.current(42) is None and not (pc.CLAIMS / '42/control-hold.json').exists()
        assert (pc.CLAIMS / '42/pid').exists() and any(r.get('status') == 'verified-stopped' for r in rows)
    finally:
        if thread.is_alive() and registration:
            registry.submit(42, registration['run'], 'stop')
            thread.join(15)
        pc.release(42)
    # Both stop and uncertain cleanup unwind through the public chain entry point.
    pc.batch_pr_reason = lambda *args: None
    pc.pr_info = lambda pr: {'headRefName': 'topic'}
    pc.drop_index = lambda path: (_ for _ in ()).throw(AssertionError('stopped worktree was cleaned'))
    preserved = work / 'preserved-worktree'
    preserved.mkdir()
    assert pc.claim(42)
    pc.set_state(42, head='head')
    def stopped(*args, **kwargs):
        try:
            raise pc.AgentStopped('operator stopped')
        finally:
            pc.drop_wt(preserved)
    pc._run_chain_py = stopped
    assert pc.run_chain(42, object()) == 'STOPPED'
    assert preserved.exists() and not (pc.CLAIMS / '42').exists()
    pc.OUR_AUTHORS = {'owner'}
    pc.exclusion = lambda *args: None
    assert 'stopped by operator' in pc.owner_reason({'number': 42, 'author': {'login': 'owner'}, 'headRefOid': 'new-head'}, '')
    assert pc.claim(42)
    original_engine = pc.chain_engine.run
    old_engine = os.environ.get('PR_CHAIN_ENGINE')
    os.environ['PR_CHAIN_ENGINE'] = 'flow'
    pc.chain_engine.run = lambda *args, **kwargs: (_ for _ in ()).throw(pc.AgentStopped('flow stop'))
    try:
        assert pc.run_chain(42, object()) == 'STOPPED'
        assert not (pc.CLAIMS / '42').exists()
    finally:
        pc.chain_engine.run = original_engine
        if old_engine is None:
            os.environ.pop('PR_CHAIN_ENGINE', None)
        else:
            os.environ['PR_CHAIN_ENGINE'] = old_engine
    assert pc.claim(42)
    hold = pc.CLAIMS / '42/control-hold.json'
    hold.write_text('{}')
    def uncertain(*args, **kwargs):
        raise pc.controlled_agent.CleanupUnverified(None, 'scope still populated')
    pc._run_chain_py = uncertain
    assert pc.run_chain(42, object()) == 'NEEDS-PERSON'
    assert hold.exists() and (pc.CLAIMS / '42/pid').exists()
print('controlled runner: PASS')
