"""A disposable supervised agent acknowledges and handles mailbox requests."""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / 'chain'))
from agent_mailbox import AgentMailbox
from agent_scope import AgentScope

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

agent = '''import json, pathlib, subprocess, sys, time
cli = [sys.executable, sys.argv[1], "--root", sys.argv[2], "--run", sys.argv[3]]
while True:
    r = subprocess.run(cli + ["poll"], capture_output=True, text=True, check=True)
    item = json.loads(r.stdout)
    if item and item["status"] == "queued":
        subprocess.run(cli + ["ack", item["id"]], check=True)
        if item["action"] == "save":
            pathlib.Path(sys.argv[4]).write_text("handoff from fake agent")
        subprocess.run(cli + ["complete", item["id"], "--detail", "handled"], check=True)
    time.sleep(.05)
'''
with tempfile.TemporaryDirectory(prefix='agent-control-integration-') as tmp:
    work = Path(tmp)
    run = 'd' * 32
    mailbox = AgentMailbox(work / 'mail', run)
    scope = AgentScope()
    with (work / 'out').open('w') as out, (work / 'err').open('w') as err:
        try:
            scope.start([sys.executable, '-c', agent, str(root / 'chain/agent_control_cli.py'),
                         str(work / 'mail'), run, str(work / 'handoff')], cwd=work, env=os.environ.copy(), stdout=out, stderr=err)
            for action, text in (('message', 'Please update tests'), ('save', '')):
                request = mailbox.submit(action, text)
                deadline = time.monotonic() + 120
                expected = 'ready_to_stop' if action == 'save' else 'completed'
                while mailbox.status(request['id'])['status'] != expected and time.monotonic() < deadline:
                    time.sleep(.05)
                assert mailbox.status(request['id'])['status'] == expected, (work / 'err').read_text()
            assert (work / 'handoff').read_text() == 'handoff from fake agent'
            assert mailbox.pending()['status'] == 'ready_to_stop'
            scope.stop()
            assert scope.process.poll() is not None
            assert mailbox.confirm_stopped(request['id'])['status'] == 'completed'
        finally:
            if scope.process is not None and scope.process.poll() is None:
                scope.stop()
print('supervised agent mailbox integration: PASS')
