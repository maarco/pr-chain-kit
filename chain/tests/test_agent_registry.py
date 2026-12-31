"""A board registration must match the current live claim and run identity."""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_registry
from agent_mailbox import AgentMailbox

if sys.platform != 'linux' or not Path('/proc/self/stat').exists():
    print('SKIP: process-generation checks require Linux /proc')
    raise SystemExit(0)


def rejected(fn):
    try:
        fn()
    except agent_registry.RegistryError:
        return
    raise AssertionError('unsafe registry operation succeeded')


with tempfile.TemporaryDirectory(prefix='agent-registry-') as tmp:
    work = Path(tmp)
    assert agent_registry.AgentRegistry(work).current(1) is None and not list(work.iterdir())
    claim = work / 'claims/42'
    claim.mkdir(parents=True)
    (claim / 'pid').write_text(str(os.getpid()))
    mailbox = work / 'prs/42/r1-review/control'
    mailbox.mkdir(parents=True)
    registry = agent_registry.AgentRegistry(work)
    run = 'a' * 32
    unit = 'pr-chain-agent-' + 'b' * 32 + '.scope'
    group = '/user.slice/' + unit
    outside = work / 'outside'
    outside.mkdir()
    pr_link = work / 'prs/43'
    pr_link.symlink_to(outside, target_is_directory=True)
    linked_claim = work / 'claims/43'
    linked_claim.mkdir(parents=True)
    (linked_claim / 'pid').write_text(str(os.getpid()))
    registry.hold(43, run, unit)
    rejected(lambda: registry.publish(43, run, unit, pr_link / 'control', group))
    assert not (outside / 'control' / run / 'requests.json').exists()
    assert registry.current(43) is None
    rejected(lambda: registry.publish(42, run, unit, work / 'outside', group))
    rejected(lambda: registry.publish(0, run, unit, mailbox, group))
    box = AgentMailbox(mailbox, run)
    registry.hold(42, run, unit)
    record = registry.publish(42, run, unit, mailbox, group)
    assert record['pid'] == os.getpid() and registry.current(42) == record
    rejected(lambda: registry.publish(42, 'c' * 32, unit, mailbox, group))
    rejected(lambda: registry.finish(42, 'c' * 32, box))
    with patch.object(agent_registry, 'process_start', return_value=record['start'] + 1):
        assert registry.current(42) is None  # same PID, different process generation
        rejected(lambda: registry.finish(42, run, box))
    assert (claim / 'control.json').exists()
    (claim / 'pid').write_text('999999999')
    assert registry.current(42) is None
    rejected(lambda: registry.finish(42, run, box))
    (claim / 'pid').write_text(str(os.getpid()))
    request = registry.submit(42, run, 'message', 'please check')
    registry.finish(42, run, box)
    assert box.status(request['id'])['status'] == 'agent_exited'
    rejected(lambda: registry.submit(42, run, 'stop'))
    assert registry.current(42) is None and (claim / 'pid').exists()
print('agent registry: PASS')
