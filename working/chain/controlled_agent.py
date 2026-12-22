"""Supervise an opted-in agent and its control mailbox; the caller owns its claim."""
import time

from agent_mailbox import MailboxError


class CleanupUnverified(BaseException):
    """The caller must retain the claim: the agent's scope might still be alive."""
    def __init__(self, scope, reason):
        super().__init__(reason)
        self.scope = scope


class RegistrationUnverified(BaseException):
    """The caller must retain the claim: the registration could not be revoked."""


def run(scope, mailbox, command, *, cwd, env, stdout, stderr, timeout=None, on_started=None, on_stopped=None, validate_save=None, before_confirm=None, interval=.1):
    """Return only after scope cleanup is verified; never release a chain claim here."""
    cleaned = False
    safe_to_unregister = False
    published = False
    try:
        process = scope.start(command, cwd=cwd, env=env, stdout=stdout, stderr=stderr)
        if on_started:
            on_started(scope)
            published = True
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            request = mailbox.pending()
            if request and request['action'] == 'stop' and request['status'] == 'queued':
                try:
                    mailbox.advance(request['id'], 'acknowledged')
                    mailbox.advance(request['id'], 'completed')  # waits for scope verification
                except MailboxError:
                    current = mailbox.pending()
                    if current is None or current.get('id') != request['id']:
                        continue  # another control operation changed the active request
                    raise
                request = mailbox.pending()
            if request and request['status'] == 'ready_to_stop':
                if request['action'] == 'save':
                    try:
                        if validate_save is None or not validate_save():
                            raise ValueError('save did not produce a nonempty handoff')
                    except (OSError, ValueError) as exc:
                        try:
                            mailbox.fail_ready(request['id'], str(exc))
                        except MailboxError:
                            current = mailbox.pending()
                            if current is not None and current.get('id') == request['id']:
                                raise
                        continue
                scope.stop()
                cleaned = True
                if before_confirm:
                    before_confirm()
                mailbox.confirm_stopped(request['id'])
                safe_to_unregister = True
                return {'reason': 'stopped', 'rc': process.returncode}
            if process.poll() is not None or (deadline is not None and time.monotonic() >= deadline):
                timed_out = process.poll() is None
                scope.stop()
                cleaned = True
                mailbox.agent_exited()
                safe_to_unregister = True
                return {'reason': 'timed_out' if timed_out else 'exited', 'rc': 124 if timed_out else process.returncode}
            time.sleep(interval)
    finally:
        if not cleaned and scope.process is not None:
            try:
                scope.stop()
                cleaned = True
            except Exception as exc:
                raise CleanupUnverified(scope, f'agent scope cleanup could not be verified: {exc}') from exc
        if cleaned and published and not safe_to_unregister:
            raise RegistrationUnverified('scope stopped but control finalization requires inspection')
        if cleaned and published and on_stopped:
            try:
                on_stopped(scope)
            except Exception as exc:
                raise RegistrationUnverified(f'agent registration could not be revoked: {exc}') from exc


def run_registered(scope, mailbox, registry, pr, command, *, cwd, env, stdout, stderr, timeout=None, validate_save=None,
                   before_confirm=None, interval=.1):
    """Publish the run only while its verified scope owns the caller's existing PR claim."""
    registry.hold(pr, mailbox.run_id, scope.unit)
    try:
        return run(scope, mailbox, command, cwd=cwd, env=env, stdout=stdout, stderr=stderr, timeout=timeout,
                   interval=interval, validate_save=validate_save, before_confirm=before_confirm,
                   on_started=lambda running: registry.publish(pr, mailbox.run_id, running.unit, mailbox.path.parent, running.group_path),
                   on_stopped=lambda running: registry.finish(pr, mailbox.run_id, mailbox))
    except (CleanupUnverified, RegistrationUnverified):
        raise
    except Exception as exc:
        if (registry.work / 'claims' / str(pr) / 'control-hold.json').exists():
            raise RegistrationUnverified(f'control hold requires inspection: {exc}') from exc
        raise
