"""A supervisor never reports a stop complete when scope cleanup fails."""
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_mailbox import AgentMailbox
from controlled_agent import CleanupUnverified, run


class FailingScope:
    process = None
    def start(self, *args, **kwargs):
        self.process = SimpleNamespace(poll=lambda: None, returncode=None)
        return self.process
    def stop(self):
        raise RuntimeError('cannot verify cgroup')


with tempfile.TemporaryDirectory(prefix='controlled-agent-') as tmp:
    mailbox = AgentMailbox(tmp, 'd' * 32)
    request = mailbox.submit('stop')
    scope = FailingScope()
    try:
        run(scope, mailbox, ['fake'], cwd=tmp, env={}, stdout=None, stderr=None)
    except CleanupUnverified as exc:
        assert exc.scope is scope and 'cannot verify cgroup' in str(exc)
    else:
        raise AssertionError('unverified cleanup was accepted')
    assert mailbox.status(request['id'])['status'] == 'ready_to_stop'
    assert mailbox.pending()['id'] == request['id']
with tempfile.TemporaryDirectory(prefix='controlled-agent-exit-') as tmp:
    mailbox = AgentMailbox(tmp, 'e' * 32)
    request = mailbox.submit('message', 'please check')
    class ExitedScope:
        process = None
        stopped = False
        def start(self, *args, **kwargs):
            self.process = SimpleNamespace(poll=lambda: 0, returncode=0)
            return self.process
        def stop(self):
            self.stopped = True
    scope = ExitedScope()
    result = run(scope, mailbox, ['fake'], cwd=tmp, env={}, stdout=None, stderr=None)
    assert scope.stopped and result == {'reason': 'exited', 'rc': 0}
    assert mailbox.status(request['id'])['status'] == 'agent_exited'
print('controlled agent failure: PASS')
