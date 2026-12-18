"""Requests are serialized and only explicit acknowledgements advance delivery."""
import json
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_mailbox import AgentMailbox, MailboxError


def must_fail(fn):
    try:
        fn()
    except MailboxError:
        return
    raise AssertionError('unsafe mailbox operation succeeded')


with tempfile.TemporaryDirectory(prefix='agent-mailbox-') as tmp:
    run = 'a' * 32
    box = AgentMailbox(tmp, run)
    other = AgentMailbox(tmp, 'b' * 32)
    must_fail(lambda: AgentMailbox(tmp, '../wrong'))
    must_fail(lambda: box.submit('message', '  '))
    barrier = threading.Barrier(3)
    results = []
    def submit(text):
        barrier.wait()
        try:
            results.append(box.submit('message', text))
        except MailboxError:
            results.append(None)
    workers = [threading.Thread(target=submit, args=(text,)) for text in ('one', 'two')]
    for worker in workers:
        worker.start()
    barrier.wait()
    for worker in workers:
        worker.join()
    requests = [r for r in results if r is not None]
    assert len(requests) == 1 and box.pending() == requests[0]
    request = requests[0]['id']
    assert box.status(request)['status'] == 'queued' and other.pending() is None
    must_fail(lambda: box.advance(request, 'completed'))
    box.advance(request, 'timed_out')
    assert box.status(request)['status'] == 'timed_out'
    must_fail(lambda: box.submit('save'))  # timeout cannot prove the agent did not receive it
    box.advance(request, 'acknowledged')  # a late acknowledgement remains observable
    box.advance(request, 'completed', 'done')
    assert box.status(request)['status'] == 'completed' and box.pending() is None
    next_request = box.submit('save')['id']
    must_fail(lambda: box.advance(request, 'acknowledged'))  # stale replies cannot alter the new run
    box.advance(next_request, 'acknowledged')
    box.advance(next_request, 'timed_out')
    box.advance(next_request, 'failed', 'could not save')
    assert box.status(next_request)['status'] == 'failed'
    saved = box.submit('save')['id']
    must_fail(lambda: box.confirm_stopped(saved))
    box.advance(saved, 'acknowledged')
    assert box.advance(saved, 'completed')['status'] == 'ready_to_stop'
    must_fail(lambda: box.submit('message', 'too soon'))
    assert box.confirm_stopped(saved)['status'] == 'completed' and box.pending() is None
    stop = box.submit('stop')['id']
    box.advance(stop, 'acknowledged')
    assert box.advance(stop, 'completed')['status'] == 'ready_to_stop'
    assert box.confirm_stopped(stop)['status'] == 'completed'
    saved = box.submit('save')['id']
    box.advance(saved, 'acknowledged')
    box.advance(saved, 'completed')
    urgent = box.submit('stop')['id']
    assert box.confirm_stopped(saved)['id'] == urgent
    assert box.status(saved)['status'] == 'superseded' and box.status(urgent)['status'] == 'completed'
    old = box.submit('message', 'pending')['id']
    urgent = box.submit('stop')['id']
    assert box.status(old)['status'] == 'superseded' and box.pending()['id'] == urgent
    must_fail(lambda: box.advance(old, 'acknowledged'))
    box.agent_exited()
    assert box.status(urgent)['status'] == 'agent_exited' and box.pending() is None
    box.file.write_text(json.dumps({'run': 'wrong', 'requests': {}}))
    must_fail(box.pending)
    box.file.write_text(json.dumps({'run': run, 'active': [], 'requests': {}}))
    must_fail(box.pending)
print('agent mailbox: PASS')
