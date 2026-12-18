"""A per-run request mailbox with explicit agent acknowledgement.

A queued request is not proof of delivery. This module is a transport primitive;
callers must bind it to a live, owned agent run and enforce their own timeouts.
"""
import fcntl
import json
import re
import uuid
from contextlib import contextmanager
from pathlib import Path

from atomic import write_json_atomic


class MailboxError(RuntimeError):
    """A request could not safely advance."""


class AgentMailbox:
    def __init__(self, root, run_id, *, create=True):
        if not isinstance(run_id, str) or not re.fullmatch(r'[0-9a-f]{32}', run_id):
            raise MailboxError('invalid agent run identity')
        self.run_id = run_id
        self.path = Path(root) / run_id
        if create:
            self.path.mkdir(parents=True, mode=0o700, exist_ok=True)
        elif not self.path.is_dir():
            raise MailboxError('agent run mailbox does not exist')
        self.lock = self.path / 'mailbox.lock'
        self.file = self.path / 'requests.json'

    @contextmanager
    def _locked(self):
        with self.lock.open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _read(self):
        try:
            data = json.loads(self.file.read_text())
        except FileNotFoundError:
            return {'run': self.run_id, 'active': None, 'requests': {}}
        except (OSError, ValueError) as exc:
            raise MailboxError('mailbox state is unreadable') from exc
        if not isinstance(data, dict) or data.get('run') != self.run_id or not isinstance(data.get('requests'), dict):
            raise MailboxError('mailbox state has the wrong identity or format')
        active = data.get('active')
        if active is not None and not isinstance(active, str):
            raise MailboxError('mailbox state has the wrong identity or format')
        return data

    def submit(self, action, message=''):
        if action not in ('message', 'save', 'stop') or not isinstance(message, str) or len(message) > 4000:
            raise MailboxError('invalid request')
        if action == 'message' and not message.strip():
            raise MailboxError('message must not be empty')
        with self._locked():
            data = self._read()
            active = data.get('active')
            if active is not None:
                previous = data['requests'].get(active)
                if not previous or action != 'stop' or previous.get('action') == 'stop':
                    raise MailboxError('another request is still pending')
                previous.update(status='superseded', detail='stop requested; prior outcome may be unknown')
            request_id = uuid.uuid4().hex
            data['requests'][request_id] = {'id': request_id, 'action': action, 'message': message, 'status': 'queued'}
            data['active'] = request_id
            write_json_atomic(self.file, data)
            return dict(data['requests'][request_id])

    def pending(self):
        with self._locked():
            data = self._read()
            active = data.get('active')
            if active is None:
                return None
            if active not in data['requests']:
                raise MailboxError('mailbox active request is missing')
            return dict(data['requests'][active])

    def records(self):
        with self._locked():
            return [dict(request) for request in self._read()['requests'].values()]

    def status(self, request_id):
        with self._locked():
            request = self._read()['requests'].get(request_id)
            return dict(request) if request else None

    def advance(self, request_id, status, detail=''):
        if status not in ('acknowledged', 'completed', 'failed', 'timed_out') or not isinstance(detail, str) or len(detail) > 4000:
            raise MailboxError('invalid request result')
        with self._locked():
            data = self._read()
            request = data['requests'].get(request_id)
            if not request or data.get('active') != request_id:
                raise MailboxError('request is no longer active')
            current = request.get('status')
            phase = request.get('timed_out_from') if current == 'timed_out' else current
            allowed = {'queued': {'acknowledged'}, 'acknowledged': {'completed', 'failed'}}
            if status == 'timed_out' and current in ('queued', 'acknowledged'):
                request['timed_out_from'] = current
            elif status not in allowed.get(phase, set()):
                raise MailboxError('invalid request transition')
            else:
                request.pop('timed_out_from', None)
            if status == 'completed' and request.get('action') in ('save', 'stop'):
                status = 'ready_to_stop'
            request.update(status=status, detail=detail)
            # A timeout has an unknown outcome; keep it active until the agent answers.
            if status in ('completed', 'failed'):
                data['active'] = None
            write_json_atomic(self.file, data)
            return dict(request)

    def confirm_stopped(self, request_id):
        """Called by the supervisor only after the owned scope is verified empty."""
        with self._locked():
            data = self._read()
            active = data.get('active')
            request = data['requests'].get(active)
            if active != request_id:
                # A queued urgent stop may supersede a save while the scope is stopping.
                if not request or request.get('action') != 'stop' or request.get('status') != 'queued':
                    raise MailboxError('request is not awaiting verified termination')
            elif not request or request.get('action') not in ('save', 'stop') or request.get('status') != 'ready_to_stop':
                raise MailboxError('request is not awaiting verified termination')
            request['status'] = 'completed'
            data['active'] = None
            write_json_atomic(self.file, data)
            return dict(request)

    def agent_exited(self):
        """Mark an unanswered request only after the supervisor verified scope cleanup."""
        with self._locked():
            data = self._read()
            active = data.get('active')
            if active is not None:
                request = data['requests'].get(active)
                if not request:
                    raise MailboxError('mailbox active request is missing')
                request.update(status='agent_exited', detail='agent exited before the request completed')
                data['active'] = None
                write_json_atomic(self.file, data)

    def fail_ready(self, request_id, detail):
        """Reject a save that did not produce a usable handoff; leave the agent running."""
        with self._locked():
            data = self._read()
            request = data['requests'].get(request_id)
            if (not request or data.get('active') != request_id or request.get('action') != 'save'
                    or request.get('status') != 'ready_to_stop'):
                raise MailboxError('save request is not awaiting validation')
            request.update(status='failed', detail=str(detail)[:4000])
            data['active'] = None
            write_json_atomic(self.file, data)
            return dict(request)
