"""Exercise scope containment with a disposable detached, SIGTERM-resistant child."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_scope import AgentScope, ScopeError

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

with tempfile.TemporaryDirectory(prefix='agent-scope-') as tmp:
    root = Path(tmp)
    ready = root / 'ready'
    child = ('import os,signal,sys,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); '
             'open(sys.argv[1]+".new","w").write(str(os.getpid())); os.replace(sys.argv[1]+".new",sys.argv[1]); time.sleep(60)')
    parent = ('import subprocess,sys,time; '
              'subprocess.Popen([sys.executable,"-c",sys.argv[2],sys.argv[1]],start_new_session=True); time.sleep(60)')
    scope = AgentScope()
    try:
        scope.stop()
        raise AssertionError('an unregistered scope must not be stopped')
    except ScopeError:
        pass
    with (root / 'out').open('w') as out, (root / 'err').open('w') as err:
        try:
            scope.start([sys.executable, '-c', parent, str(ready), child], cwd=root, env=os.environ.copy(), stdout=out, stderr=err)
            deadline = time.monotonic() + 120
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(.05)
            assert ready.exists(), (root / 'err').read_text()
            pid = int(ready.read_text())
            assert scope.unit in Path(f'/proc/{pid}/cgroup').read_text()
            scope.stop()
            status = Path(f'/proc/{pid}/status')
            assert not status.exists() or '\nState:\tZ' in status.read_text()
        finally:
            if scope.registered and scope.process.poll() is None:
                scope.stop()
# A startup timeout does not release ownership or prevent later cleanup.
with tempfile.TemporaryDirectory(prefix='agent-scope-startup-') as tmp:
    root = Path(tmp)
    scope = AgentScope()
    with (root / 'out').open('w') as out, (root / 'err').open('w') as err:
        try:
            try:
                scope.start([sys.executable, '-c', 'import time; time.sleep(60)'], cwd=root,
                            env=os.environ.copy(), stdout=out, stderr=err, startup_timeout=0)
                raise AssertionError('zero startup timeout unexpectedly succeeded')
            except ScopeError:
                assert scope.process is not None and not scope.registered
            deadline = time.monotonic() + 120
            while scope._state() != 'active' and scope.process.poll() is None and time.monotonic() < deadline:
                time.sleep(.05)
            assert scope._state() == 'active'
            scope.stop()
            assert scope.process.poll() is not None
        finally:
            if scope.process is not None and scope.process.poll() is None:
                scope.stop()
# The agent can exit while a detached child remains; its original cgroup is still owned.
with tempfile.TemporaryDirectory(prefix='agent-scope-exit-') as tmp:
    root = Path(tmp)
    ready = root / 'ready'
    child = ('import os,signal,sys,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); '
             'open(sys.argv[1]+".new","w").write(str(os.getpid())); os.replace(sys.argv[1]+".new",sys.argv[1]); time.sleep(60)')
    parent = ('import subprocess,sys,time; '
              'subprocess.Popen([sys.executable,"-c",sys.argv[2],sys.argv[1]],start_new_session=True); '
              'time.sleep(1)')
    scope = AgentScope()
    with (root / 'out').open('w') as out, (root / 'err').open('w') as err:
        try:
            scope.start([sys.executable, '-c', parent, str(ready), child], cwd=root, env=os.environ.copy(), stdout=out, stderr=err)
            scope.process.wait(timeout=120)
            assert ready.exists() and scope.group_path
            pid = int(ready.read_text())
            assert scope.unit in Path(f'/proc/{pid}/cgroup').read_text()
            scope.stop()
            status = Path(f'/proc/{pid}/status')
            assert not status.exists() or '\nState:\tZ' in status.read_text()
        finally:
            if scope.process is not None:
                try:
                    scope.stop()
                except ScopeError:
                    pass
# An already-finished, empty scope can be verified even after systemd unloads it.
with tempfile.TemporaryDirectory(prefix='agent-scope-empty-') as tmp:
    scope = AgentScope()
    with (Path(tmp) / 'out').open('w') as out:
        scope.start([sys.executable, '-c', 'import time; time.sleep(1)'], cwd=tmp, env=os.environ.copy(), stdout=out, stderr=out)
        scope.process.wait(timeout=120)
        scope.stop()
# The scope launcher may use the host bus, but the agent receives only its filtered environment.
with tempfile.TemporaryDirectory(prefix='agent-scope-env-') as tmp:
    root = Path(tmp)
    result = root / 'environment.json'
    program = ('import json,os,sys,time; open(sys.argv[1]+".new","w").write(json.dumps(dict(os.environ))); '
               'os.replace(sys.argv[1]+".new",sys.argv[1]); time.sleep(60)')
    scope = AgentScope()
    with (root / 'out').open('w') as out:
        try:
            scope.start([sys.executable, '-c', program, str(result)], cwd=root,
                        env={'PATH': os.defpath, 'CONTROL_TEST': 'present'}, stdout=out, stderr=out)
            deadline = time.monotonic() + 120
            while not result.exists() and time.monotonic() < deadline:
                time.sleep(.05)
            assert result.exists()
            received = json.loads(result.read_text())
            assert received.get('CONTROL_TEST') == 'present'
            assert 'DBUS_SESSION_BUS_ADDRESS' not in received and 'XDG_RUNTIME_DIR' not in received
            scope.stop()
        finally:
            if scope.process is not None and scope.process.poll() is None:
                scope.stop()
print('agent scope containment: PASS')
