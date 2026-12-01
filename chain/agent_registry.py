"""Bind one controllable agent run to its live per-PR claim.

This registry never signals processes or releases claims. All changes are made
under the existing claim lock, and stale entries are left untouched.
"""
import fcntl
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path

from atomic import write_json_atomic


class RegistryError(RuntimeError):
    """The current run could not be identified safely."""


def process_start(pid):
    """Linux start ticks distinguish a live process from a reused PID."""
    try:
        text = Path(f'/proc/{pid}/stat').read_text()
        fields = text.rsplit(')', 1)[1].split()
        if fields[0] == 'Z':
            return None
        return int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


class AgentRegistry:
    def __init__(self, work):
        self.work = Path(work)

    def _pr(self, number):
        if type(number) is not int or number <= 0:
            raise RegistryError('invalid pull request number')
        return str(number)

    @contextmanager
    def _locked(self, number):
        number = self._pr(number)
        locks = self.work / 'claim-locks'
        locks.mkdir(parents=True, exist_ok=True)
        with (locks / number).open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield self.work / 'claims' / number
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _mailbox(self, number, value):
        if not isinstance(value, str):
            raise RegistryError('invalid mailbox location')
        root = (self.work / 'prs' / self._pr(number)).resolve()
        path = Path(value).resolve()
        if path == root or root not in path.parents:
            raise RegistryError('mailbox is outside the pull request work directory')
        return str(path)

    def _read(self, claim, number):
        try:
            pid = int((claim / 'pid').read_text().strip())
            record = json.loads((claim / 'control.json').read_text())
            if (not isinstance(record, dict) or record.get('pid') != pid or type(pid) is not int or pid <= 0
                    or not re.fullmatch(r'[0-9a-f]{32}', record.get('run', ''))
                    or not re.fullmatch(r'pr-chain-agent-[0-9a-f]{32}\.scope', record.get('unit', ''))
                    or type(record.get('start')) is not int or record.get('start') != process_start(pid)):
                return None
            self._mailbox(number, record.get('mailbox'))
            return record
        except (OSError, ValueError, TypeError, RegistryError):
            return None

    def publish(self, number, run_id, unit, mailbox_root):
        if (not isinstance(run_id, str) or not re.fullmatch(r'[0-9a-f]{32}', run_id)
                or not isinstance(unit, str) or not re.fullmatch(r'pr-chain-agent-[0-9a-f]{32}\.scope', unit)):
            raise RegistryError('invalid agent identity')
        mailbox_root = self._mailbox(number, str(mailbox_root))
        with self._locked(number) as claim:
            try:
                pid = int((claim / 'pid').read_text().strip())
            except (OSError, ValueError) as exc:
                raise RegistryError('pull request claim is missing') from exc
            start = process_start(pid)
            if pid != os.getpid() or start is None:
                raise RegistryError('this process does not own the live claim')
            if (claim / 'control.json').exists():
                raise RegistryError('the claim already has an agent registration')
            record = {'pid': pid, 'start': start, 'run': run_id, 'unit': unit, 'mailbox': mailbox_root}
            write_json_atomic(claim / 'control.json', record)
            return record

    def current(self, number):
        with self._locked(number) as claim:
            return self._read(claim, number)

    def revoke(self, number, run_id):
        with self._locked(number) as claim:
            record = self._read(claim, number)
            if not record or record['run'] != run_id or record['pid'] != os.getpid():
                raise RegistryError('the registration no longer belongs to this run')
            (claim / 'control.json').unlink()
