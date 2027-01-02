"""A real user scope stops when a pending message is superseded by stop."""
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / 'chain'))
from agent_mailbox import AgentMailbox
from agent_scope import AgentScope
from controlled_agent import run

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
with tempfile.TemporaryDirectory(prefix='controlled-agent-systemd-') as tmp:
    mailbox = AgentMailbox(tmp, 'f' * 32)
    started = threading.Event()
    result = []
    scope = AgentScope()
    with (Path(tmp) / 'out').open('w') as out:
        def supervise():
            try:
                result.append(run(scope, mailbox, [sys.executable, '-c', 'import time; time.sleep(60)'],
                                  cwd=tmp, env=os.environ.copy(), stdout=out, stderr=out, on_started=lambda scope: started.set()))
            except Exception as exc:  # noqa: BLE001 - surface thread failures to the test
                result.append(exc)
        thread = threading.Thread(target=supervise)
        thread.start()
        try:
            assert started.wait(120)
            old = mailbox.submit('message', 'please check this')
            stop = mailbox.submit('stop')
            thread.join(120)
            assert not thread.is_alive()
            assert result and isinstance(result[0], dict) and result[0]['reason'] == 'stopped', result
            assert mailbox.status(old['id'])['status'] == 'superseded'
            assert mailbox.status(stop['id'])['status'] == 'completed'
            assert scope.process.poll() is not None
        finally:
            if thread.is_alive() and scope.process is not None:
                scope.stop()
                thread.join(120)
print('controlled agent systemd: PASS')
