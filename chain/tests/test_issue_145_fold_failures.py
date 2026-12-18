"""Resource errors from the fold command must not be mistaken for conflicts or PR failures."""
import fixture_config  # noqa: E402,I001
import errno
import importlib.machinery
import importlib.util
import os
import tempfile
import types
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='issue145-exit-') as tmp:
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp,
                      PR_CHAIN_WT_ROOT=str(Path(tmp) / 'wt'))
    loader = importlib.machinery.SourceFileLoader('prchain_issue145_exit', str(root / 'bin/pr-chain'))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    info = {'isCrossRepository': False}
    pc.DRY = False
    pc.pr_info = lambda _: info
    pc.fetch = lambda _: 'base'
    pc.branch_head = lambda _: 'head'
    pc.needs_main = lambda *_: True
    pc.log = lambda *_: None
    pc.ledger = lambda **_: None
    pc.fold_worktree = lambda _: Path(tmp)
    pc.heal_train = lambda _: None
    pc.FOLD_LOCKS = Path(tmp) / 'locks'
    for rc in (1, 2, 3):
        def run(*args, _rc=rc, **kwargs):
            if 'fold.py' in str(args):
                return types.SimpleNamespace(returncode=_rc, stdout='', stderr='fatal: cannot write: Disk quota exceeded')
            return types.SimpleNamespace(returncode=0, stdout='', stderr='')
        pc.sh = run
        assert isinstance(pc.fold_or_red(1), pc.FoldResource), rc
    pc.heal_train = lambda _: (_ for _ in ()).throw(OSError(errno.ENOSPC, 'No space left on device'))
    assert isinstance(pc.fold_or_red(1), pc.FoldResource)
print('issue 145 fold errors: PASS')
