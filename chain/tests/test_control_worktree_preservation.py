"""A stopped agent's clean but committed detached worktree must not be removed."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import subprocess
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='control-worktree-') as tmp:
    base = Path(tmp)
    repo, wt = base / 'repo', base / 'wt'
    repo.mkdir()
    def git(*args, cwd=repo):
        return subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()
    git('init', '-q')
    git('config', 'user.name', 'Control Test')
    git('config', 'user.email', 'control@example.invalid')
    (repo / 'file').write_text('initial\n')
    git('add', 'file')
    git('commit', '-qm', 'initial')
    git('worktree', 'add', '--detach', str(wt), 'HEAD')
    (wt / 'file').write_text('saved work\n')
    git('add', 'file', cwd=wt)
    git('commit', '-qm', 'saved', cwd=wt)
    saved = git('rev-parse', 'HEAD', cwd=wt)
    assert not git('status', '--porcelain', cwd=wt)
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(base / 'work'))
    loader = importlib.machinery.SourceFileLoader('control_worktree_test', str(root / 'bin/pr-chain'))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    try:
        try:
            raise pc.AgentStopped('saved')
        finally:
            pc.drop_wt(wt)
    except pc.AgentStopped:
        pass
    assert wt.is_dir() and git('rev-parse', 'HEAD', cwd=wt) == saved
    assert (wt / 'file').read_text() == 'saved work\n'
    pc.wt_for = lambda outdir: wt
    result = pc.preserve_control_ref(42, wt, base / 'stage', 'a' * 32)
    assert 'saved commit ref' in result
    ref = 'refs/pr-chain/agent-stops/42/' + 'a' * 32
    assert git('rev-parse', ref) == saved
    git('worktree', 'remove', str(wt))
    assert git('rev-parse', ref) == saved
    wt.mkdir()
    assert 'could not preserve' in pc.preserve_control_ref(42, wt, base / 'stage', 'b' * 32)
print('stopped worktree preservation: PASS')
