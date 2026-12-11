"""Cached board lists disclose refresh failures and recover after a successful read."""
import importlib.machinery
import importlib.util
import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix='board-refresh-') as tmp:
    os.environ.update(PR_CHAIN_CONFIG=str(root / 'chain/tests/test-config.toml'), KIT_WORK=tmp)
    loader = importlib.machinery.SourceFileLoader('board_refresh_failure', str(root / 'bin/pr-chain-board'))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(board)
    board.gh_cache['list:open'] = (time.time(), [])
    board.tok_maps = lambda: ({}, {})
    board.usd_maps = lambda: ({}, {})
    with patch.object(board.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stderr='offline')):
        assert board.pr_list('open', fresh=True)['warning'] == 'GitHub refresh failed; showing cached pull requests'
    with patch.object(board.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='[]')):
        assert board.pr_list('open', fresh=True)['warning'] == ''
    board.gh_cache['ilist:open'] = (time.time(), [])
    with patch.object(board.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stderr='offline')):
        assert board.issue_list('open', fresh=True)['warning'] == 'GitHub refresh failed; issue data may be incomplete'
    with patch.object(board.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='[]')):
        assert board.issue_list('open', fresh=True)['warning'] == ''
print('board refresh failure: PASS')
