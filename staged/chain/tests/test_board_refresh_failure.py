"""Cached board lists disclose refresh failures and recover after a successful read."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='board-refresh-') as tmp:
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp)
    loader = importlib.machinery.SourceFileLoader('board_refresh_failure', str(root / 'bin/pr-chain-board'))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(board)
    board.gh_cache['list:open'] = (time.time(), [])
    board.tok_maps = lambda: ({}, {})
    board.usd_maps = lambda: ({}, {})
    def offline(*_a, **_k):
        raise RuntimeError('offline')

    # Lists come through the GitHub client (#353); a failed read flags the cached list, a good read clears the flag.
    board.pr_rows = offline
    assert board.pr_list('open', fresh=True)['warning'] == 'GitHub refresh failed; showing cached pull requests'
    board.pr_rows = lambda which: []
    assert board.pr_list('open', fresh=True)['warning'] == ''
    board.gh_cache['ilist:open'] = (time.time(), [])
    board.gh_cache['issue-pr-references'] = (time.time(), [])
    board.issue_rows = offline
    board.github.run = offline
    assert board.issue_list('open', fresh=True)['warning'] == 'GitHub refresh failed; issue data may be incomplete'
    board.issue_rows = lambda which: []
    board.github.run = lambda *a, **k: SimpleNamespace(returncode=0, stdout='[]')
    assert board.issue_list('open', fresh=True)['warning'] == ''
print('board refresh failure: PASS')
