"""The board includes items beyond its former list cutoffs."""
import importlib.machinery
import importlib.util
import os
import tempfile
import time
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory() as tmp:
    os.environ.update(PR_CHAIN_CONFIG=str(root / 'chain/tests/test-config.toml'), KIT_WORK=tmp)
    loader = importlib.machinery.SourceFileLoader('board_full_lists', str(root / 'bin/pr-chain-board'))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(board)
    prs = [{'number': n, 'title': f'PR {n}', 'headRefName': f'pr-{n}', 'isDraft': False, 'state': 'OPEN',
                'updatedAt': '2026-01-01', 'additions': 0, 'deletions': 0, 'changedFiles': 0} for n in range(1, 321)]
    issues = [{'number': n, 'title': f'Issue {n}', 'state': 'OPEN', 'updatedAt': '2026-01-01', 'createdAt': '2026-01-01'}
              for n in range(1, 321)]
    references = [{'number': n, 'body': f'Refs #{n}'} for n in range(1, 321)]

    def fake_gh(key, ttl, args, fresh=False):
        board.gh_cache[key] = (time.time(), [])
        limit = int(args[args.index('--limit') + 1])
        if key.startswith('list:'):
            return prs[:limit]
        if key.startswith('ilist:'):
            return issues[:limit]
        if key == 'issue-pr-references':
            return references[:limit]
        raise AssertionError(key)

    board.gh_json = fake_gh
    board.tok_maps = lambda: ({}, {})
    board.usd_maps = lambda: ({}, {})
    board.chain_state = lambda n: None
    board.issue_chain = lambda n: None
    assert len(board.pr_list('open')['prs']) == 320
    assert len(board.issue_list('closed')['issues']) == 320
    by_number = {item['n']: item for item in board.issue_list('open')['issues']}
    assert len(by_number) == 320 and by_number[320]['prs'][0]['n'] == 320
print('board full lists: PASS')
