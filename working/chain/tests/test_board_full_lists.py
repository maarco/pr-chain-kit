"""The board includes items beyond its former list cutoffs."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory() as tmp:
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp)
    cache = Path(tmp) / 'board-gh-cache.json'
    cache.write_text(json.dumps({'list:open': [time.time(), ['old capped']], 'issue-pr-references': [time.time(), []],
                                 'pr:12': [time.time(), {'number': 12}]}))
    loader = importlib.machinery.SourceFileLoader('board_full_lists', str(root / 'bin/pr-chain-board'))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(board)
    assert 'list:open' not in board.gh_cache and 'issue-pr-references' not in board.gh_cache
    assert board.gh_cache['pr:12'][1]['number'] == 12
    board.gh_cache['list:open'] = (time.time(), ['complete'])
    board.gh_save()
    reloaded = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(reloaded)
    assert reloaded.gh_cache['list:open'][1] == ['complete']
    prs = [{'number': n, 'title': f'PR {n}', 'headRefName': f'pr-{n}', 'isDraft': False, 'state': 'OPEN',
                'updatedAt': '2026-01-01', 'additions': 0, 'deletions': 0, 'changedFiles': 0} for n in range(1, 321)]
    issues = [{'number': n, 'title': f'Issue {n}', 'state': 'OPEN', 'updatedAt': '2026-01-01', 'createdAt': '2026-01-01'}
              for n in range(1, 321)]
    references = [{'number': n, 'body': f'Refs #{n}'} for n in range(1, 321)]

    class FakeClient:  # the board lists open PRs and issues through the GitHub client (#353)
        def prs(self, state="open", max_pages=10, limit=None, **_):
            rows = [dict(r, headRefOid=f"sha{r['number']}") for r in prs]
            return rows[:limit] if limit else rows

        def issues(self, state="open", max_pages=10, limit=None, **_):
            return issues[:limit] if limit else issues

        def checks(self, sha, **_):
            return []

    board.gh_client = lambda: FakeClient()

    def fake_run(args, **_):
        limit = int(args[args.index('--limit') + 1])
        return SimpleNamespace(stdout=json.dumps(issues[:limit]))

    board.github.run = fake_run

    def fake_gh(key, ttl, args, fresh=False):
        if key == 'repocounts':
            data = {'data': {'repository': {'issues': {'totalCount': 320}, 'pullRequests': {'totalCount': 320}}}}
            board.gh_cache[key] = (time.time(), data)
            return data
        board.gh_cache[key] = (time.time(), [])
        if callable(args):
            return args()
        limit = int(args[args.index('--limit') + 1])
        if key == 'issue-pr-references':
            return references[:limit]
        raise AssertionError(key)

    board.gh_json = fake_gh
    spend_map_calls = {'tok': 0, 'usd': 0}

    def tok_maps():
        spend_map_calls['tok'] += 1
        return {}, {}

    def usd_maps():
        spend_map_calls['usd'] += 1
        return {}, {}

    board.tok_maps = tok_maps
    board.usd_maps = usd_maps
    board.chain_state = lambda n: None
    board.issue_chain = lambda n: None
    assert len(board.pr_list('open')['prs']) == 320
    assert spend_map_calls == {'tok': 1, 'usd': 1}, spend_map_calls
    assert len(board.issue_list('closed')['issues']) == 320
    assert spend_map_calls == {'tok': 2, 'usd': 2}, spend_map_calls
    by_number = {item['n']: item for item in board.issue_list('open')['issues']}
    assert len(by_number) == 320 and by_number[320]['prs'][0]['n'] == 320
    assert spend_map_calls == {'tok': 3, 'usd': 3}, spend_map_calls
print('board full lists: PASS')
