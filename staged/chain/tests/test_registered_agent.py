"""Registration survives unverified cleanup and never releases the PR claim."""
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_mailbox import AgentMailbox
from agent_registry import AgentRegistry
from controlled_agent import CleanupUnverified, RegistrationUnverified, run_registered

if sys.platform != 'linux' or not Path('/proc/self/stat').exists():
    print('SKIP: process-generation checks require Linux /proc')
    raise SystemExit(0)


class Scope:
    unit = 'pr-chain-agent-' + 'b' * 32 + '.scope'
    process = None
    group_path = '/user.slice/' + unit
    def __init__(self, fail):
        self.fail = fail
    def start(self, *args, **kwargs):
        self.process = SimpleNamespace(poll=lambda: None, returncode=None)
        return self.process
    def stop(self):
        if self.fail:
            raise RuntimeError('cgroup is still populated')
        self.process.returncode = -15


for fail in (False, True):
    with tempfile.TemporaryDirectory(prefix='registered-agent-') as tmp:
        work = Path(tmp)
        claim = work / 'claims/42'
        claim.mkdir(parents=True)
        (claim / 'pid').write_text(str(os.getpid()))
        mailbox = AgentMailbox(work / 'prs/42/r1-review/control', 'a' * 32)
        request = mailbox.submit('stop')
        registry = AgentRegistry(work)
        scope = Scope(fail)
        try:
            result = run_registered(scope, mailbox, registry, 42, ['fake'], cwd=tmp, env={}, stdout=None, stderr=None)
            assert not fail and result['reason'] == 'stopped'
        except CleanupUnverified:
            assert fail
        assert (claim / 'pid').exists()  # this helper never releases the PR claim
        assert (claim / 'control-hold.json').exists() == fail
        current = registry.current(42)
        assert (current is not None) == fail
        assert mailbox.status(request['id'])['status'] == ('ready_to_stop' if fail else 'completed')
# A failed preservation step must not acknowledge stop or remove the durable hold.
with tempfile.TemporaryDirectory(prefix='registered-agent-preserve-') as tmp:
    work = Path(tmp)
    claim = work / 'claims/42'
    claim.mkdir(parents=True)
    (claim / 'pid').write_text(str(os.getpid()))
    mailbox = AgentMailbox(work / 'prs/42/r1-fix/control', 'a' * 32)
    request = mailbox.submit('stop')
    registry = AgentRegistry(work)
    def cannot_preserve():
        raise RuntimeError('Git ref could not be saved')
    try:
        run_registered(Scope(False), mailbox, registry, 42, ['fake'], cwd=tmp, env={}, stdout=None, stderr=None,
                       before_confirm=cannot_preserve)
    except RegistrationUnverified:
        pass
    else:
        raise AssertionError('failed preservation released the hold')
    assert (claim / 'control-hold.json').exists() and registry.current(42) is not None
    assert mailbox.status(request['id'])['status'] == 'ready_to_stop'
print('registered agent lifecycle: PASS')
