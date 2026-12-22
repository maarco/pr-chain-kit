"""Issue rows combine GitHub and chain-recorded PR links without duplicates."""
import fixture_config  # noqa: E402,I001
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
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(work),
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
    rows = [issue(1, [11]), issue(2, [22]), issue(3), issue(4), issue(5)]
    prs = [{'number': 11, 'body': 'Fixes #1'}, {'number': 33, 'body': 'Refs #3\n\nDetails'},
           {'number': 44, 'body': 'Discussion mentions #4 but does not link it.'},
           {'number': 55, 'body': 'Close #5'}]
    def fake(key, ttl, args, fresh=False):
        board.gh_cache[key] = (time.time(), [])
        if key == 'repocounts':
            return {'data': {'repository': {'issues': {'totalCount': len(rows)}, 'pullRequests': {'totalCount': len(prs)}}}}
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
    assert [p['n'] for p in result[5]['prs']] == [55]
    # A PR beyond the old 300-item window can still reference an issue in the board.
    rows.append(issue(42))
    prs[:] = [{'number': n, 'body': 'Unrelated'} for n in range(1, 301)] + [{'number': 301, 'body': 'Refs #42'}]
    def limited(key, ttl, args, fresh=False):
        board.gh_cache[key] = (time.time(), [])
        if key == 'repocounts':
            return {'data': {'repository': {'issues': {'totalCount': len(rows)}, 'pullRequests': {'totalCount': len(prs)}}}}
        if key == 'ilist:open':
            return rows
        if key == 'issue-pr-references':
            return prs[:int(args[args.index('--limit') + 1])]
        raise AssertionError(key)
    board.gh_json = limited
    expanded = {row['n']: row for row in board.issue_list('open')['issues']}
    assert [p['n'] for p in expanded[42]['prs']] == [301]
    board.gh_json = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('offline'))
    assert board.issue_pr_references() == {}
    assert [p['n'] for p in board.issue_row(rows[1])['prs']] == [22]
    board.repo_view = lambda: {'prs': None}
    all_open_prs = [{'number': n, 'body': 'Refs #42' if n == 301 else 'Unrelated'} for n in range(1, 302)]
    def paginated(key, ttl, args, fresh=False):
        assert args[:3] == ['api', '--paginate', '--slurp']
        return [all_open_prs]
    board.gh_json = paginated
    assert [301] == sorted(board.issue_pr_references().get(42, set()))
    board.repo_view = lambda: {'prs': 1}
    board.gh_json = lambda *args, **kwargs: [{'number': 77, 'body': 'Refs #3, #4'}]
    assert board.issue_pr_references() == {3: {77}, 4: {77}}
    board.gh_json = lambda *args, **kwargs: [{'number': 77, 'body': 'Resolves #3, resolves #4'}]
    assert board.issue_pr_references() == {3: {77}, 4: {77}}
    board.repo_view = lambda: {'prs': 1}
    board.gh_cache['repocounts'] = (time.time() - 61, {'data': {'repository': {'issues': {'totalCount': 1}, 'pullRequests': {'totalCount': 1}}}})
    current_prs = [{'number': 101, 'body': 'Unrelated'}, {'number': 102, 'body': 'Refs #42'}]
    def stale_count(key, ttl, args, fresh=False):
        if key == 'repocounts':
            return {'data': {'repository': {'issues': {'totalCount': 1}, 'pullRequests': {'totalCount': 1}}}}
        if key == 'issue-pr-references':
            return [current_prs[0]] if '--limit' in args else [current_prs]
        raise AssertionError(key)
    board.gh_json = stale_count
    assert board.issue_pr_references() == {42: {102}}
    page = (root / 'chain/board/issues.html').read_text(encoding='utf-8')
    assert 'const badge=i.prs.length?' in page
    assert "'PR #'+i.prs[0].n:i.prs.length+' PRs'" in page
    assert '<span class="title-text">${esc(i.title)}</span>${badge}' in page
print('issue pull-request links: PASS')
