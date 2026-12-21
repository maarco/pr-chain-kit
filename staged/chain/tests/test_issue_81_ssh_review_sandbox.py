"""SSH review worktrees stay read-only when their protected parent is controller-only."""
import pathlib
import shlex
import sys
import tarfile
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from chain import runners

with tempfile.TemporaryDirectory(prefix='issue81-ssh-') as tmp:
    worktree = pathlib.Path(tmp) / 'worktrees' / 'review'
    worktree.mkdir(parents=True)
    calls = []
    def fake_run(args, **kwargs):
        command = args[-1]
        calls.append(command)
        if 'tar -czf -' in command:
            with tarfile.open(fileobj=kwargs['stdout'], mode='w:gz'):
                pass
        return SimpleNamespace(returncode=0)
    # This is the real legacy reviewer shape: root writable, worktree parent read-only.
    cmd = ['/usr/bin/bwrap', '--dev-bind', '/', '/', '--ro-bind', str(worktree.parent), str(worktree.parent), '--', 'agent']
    with patch.object(runners.subprocess, 'run', fake_run):
        assert runners.SSHTransport().run('host', cmd, worktree, {}, 10) == 0
    command = next(c for c in calls if c.startswith('cd '))
    remote = shlex.split(command.split(' && ', 1)[0])[1]
    parts = shlex.split(command.split(' && ', 1)[1])
    assert any(parts[i:i+3] == ['--ro-bind', remote, remote] for i in range(len(parts)-2)), command
print('issue 81 remote review sandbox: PASS')
