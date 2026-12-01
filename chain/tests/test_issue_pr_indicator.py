"""Issue rows combine GitHub and chain-recorded PR links without duplicates."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import tempfile
import time

root = pathlib.Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory() as tmp:
    work = pathlib.Path(tmp)
    os.environ.update(PR_CHAIN_CONFIG=str(root / 'chain/tests/test-config.toml'), KIT_WORK=str(work),
                      PR_CHAIN_WT_ROOT=str(work / 'wt'))
    loader = importlib.machinery.SourceFileLoader('board_issue_pr_indicator', str(root / 'bin/pr-chain-board'))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(board)
    issue_dir = work / 'issues' / '2'
    issue_dir.mkdir(parents=True)
    (issue_dir / 'STATE.json').write_text(json.dumps({'status': 'pr-opened', 'pr': '22'}))
    def issue(n, links=()):
        return {'number': n, 'title': f'Issue {n}', 'state': 'OPEN', 'updatedAt': '2026-01-01', 'createdAt': '2026-01-01',
                'closedByPullRequestsReferences': [{'number': p} for p in links]}
    rows = [issue(1, [11]), issue(2, [22]), issue(3), issue(4)]
    prs = [{'number': 11, 'body': 'Fixes #1'}, {'number': 33, 'body': 'Refs #3\n\nDetails'},
           {'number': 44, 'body': 'Discussion mentions #4 but does not link it.'}]
    def fake(key, ttl, args, fresh=False):
        board.gh_cache[key] = (time.time(), [])
        if key == 'ilist:open':
            return rows
        if key == 'issue-pr-references':
            return prs
        raise AssertionError(key)
    board.gh_json = fake
    board.tok_maps = lambda: ({}, {})
    board.usd_maps = lambda: ({}, {})
    result = {row['n']: row for row in board.issue_list('open')['issues']}
    assert [p['n'] for p in result[1]['prs']] == [11]
    assert [p['n'] for p in result[2]['prs']] == [22]
    assert [p['n'] for p in result[3]['prs']] == [33]
    assert result[4]['prs'] == []
    board.gh_json = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('offline'))
    assert board.issue_pr_references() == {}
    assert [p['n'] for p in board.issue_row(rows[1])['prs']] == [22]
print('issue pull-request links: PASS')
