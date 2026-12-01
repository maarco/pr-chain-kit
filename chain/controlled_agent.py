"""Supervise an opted-in agent and its control mailbox; the caller owns its claim."""
import time

from agent_mailbox import MailboxError


class CleanupUnverified(RuntimeError):
    """The caller must retain the claim: the agent's scope might still be alive."""
    def __init__(self, scope, reason):
        super().__init__(reason)
        self.scope = scope


def run(scope, mailbox, command, *, cwd, env, stdout, stderr, timeout=None, on_started=None, interval=.1):
    """Return only after scope cleanup is verified; never release a chain claim here."""
    cleaned = False
    try:
        process = scope.start(command, cwd=cwd, env=env, stdout=stdout, stderr=stderr)
        if on_started:
            on_started(scope)
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            request = mailbox.pending()
            if request and request['action'] == 'stop' and request['status'] == 'queued':
                try:
                    mailbox.advance(request['id'], 'acknowledged')
                    mailbox.advance(request['id'], 'completed')  # waits for scope verification
                except MailboxError:
                    continue  # another control operation changed the active request
                request = mailbox.pending()
            if request and request['status'] == 'ready_to_stop':
                scope.stop()
                cleaned = True
                # An urgent stop may supersede a save while termination is in progress.
                current = mailbox.pending()
                if current and current['id'] != request['id'] and current['action'] == 'stop' and current['status'] == 'queued':
                    mailbox.advance(current['id'], 'acknowledged')
                    mailbox.advance(current['id'], 'completed')
                    request = current
                mailbox.confirm_stopped(request['id'])
                return {'reason': 'stopped', 'rc': process.returncode}
            if process.poll() is not None or (deadline is not None and time.monotonic() >= deadline):
                timed_out = process.poll() is None
                scope.stop()
                cleaned = True
                mailbox.agent_exited()
                return {'reason': 'timed_out' if timed_out else 'exited', 'rc': 124 if timed_out else process.returncode}
            time.sleep(interval)
    finally:
        if not cleaned and scope.process is not None:
            try:
                scope.stop()
            except Exception as exc:
                raise CleanupUnverified(scope, f'agent scope cleanup could not be verified: {exc}') from exc
