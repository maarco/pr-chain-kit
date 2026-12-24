"""Scope termination must fail closed when process state cannot be verified."""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_scope


def attempt(*, state='inactive', contents='populated 0\n', stop_rc=0, read_error=None):
    with (patch.object(agent_scope.sys, 'platform', 'linux'), patch.object(agent_scope.shutil, 'which', return_value='/bin/tool'),
          patch.object(Path, 'is_file', return_value=True)):
        scope = agent_scope.AgentScope()
    scope.process = SimpleNamespace(wait=lambda **kwargs: 0, poll=lambda: None)
    def run(args, **kwargs):
        if 'show' in args:
            return SimpleNamespace(returncode=0, stdout='/user.slice/' + scope.unit, stderr='')
        return SimpleNamespace(returncode=stop_rc, stdout='', stderr='failed')
    with (patch.object(agent_scope.subprocess, 'run', side_effect=run),
          patch.object(scope, '_state', return_value=state),
          patch.object(Path, 'read_text', side_effect=read_error or (lambda *args, **kwargs: contents))):
        scope.stop()


def rejected(**kwargs):
    try:
        attempt(**kwargs)
    except agent_scope.ScopeError:
        return
    raise AssertionError(f'unverified stop was accepted: {kwargs}')


with (patch.object(agent_scope.sys, 'platform', 'linux'), patch.object(agent_scope.shutil, 'which', return_value='/bin/tool'),
      patch.object(Path, 'is_file', return_value=False)):
    try:
        agent_scope.AgentScope()
    except agent_scope.ScopeError:
        pass
    else:
        raise AssertionError('cgroup v1 or unavailable cgroup v2 was accepted')

attempt()
rejected(state='active')
rejected(contents='populated 1\n')
rejected(contents='not valid cgroup data\n')
rejected(read_error=PermissionError('cannot inspect'))
rejected(stop_rc=1)
print('agent scope failure handling: PASS')
