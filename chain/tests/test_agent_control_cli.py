"""A fake agent can poll and acknowledge only its own pending request."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / 'chain'))
from agent_mailbox import AgentMailbox

with tempfile.TemporaryDirectory(prefix='agent-control-cli-') as tmp:
    run = 'a' * 32
    box = AgentMailbox(tmp, run)
    request = box.submit('message', 'Please update the tests')
    cli = [sys.executable, str(root / 'chain/agent_control_cli.py'), '--root', tmp, '--run', run]
    def invoke(*args):
        return subprocess.run([*cli, *args], capture_output=True, text=True, check=False)
    unknown = subprocess.run([sys.executable, str(root / 'chain/agent_control_cli.py'), '--root', tmp, '--run', 'c' * 32, 'poll'],
                             capture_output=True, text=True, check=False)
    assert unknown.returncode != 0 and not (Path(tmp) / ('c' * 32)).exists()
    polled = invoke('poll')
    assert polled.returncode == 0 and json.loads(polled.stdout)['message'] == 'Please update the tests'
    assert box.status(request['id'])['status'] == 'queued'  # reading is not acknowledgement
    wrong = invoke('ack', 'b' * 32)
    assert wrong.returncode != 0 and box.status(request['id'])['status'] == 'queued'
    assert invoke('ack', request['id']).returncode == 0
    assert box.status(request['id'])['status'] == 'acknowledged'
    done = invoke('complete', request['id'], '--detail', 'updated tests')
    assert done.returncode == 0 and box.status(request['id'])['status'] == 'completed'
    assert json.loads(invoke('poll').stdout) is None
print('agent control CLI: PASS')
