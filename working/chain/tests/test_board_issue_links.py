"""The PR detail reflects the issue-link gate on main and its accepted references."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
os.environ['PR_CHAIN_CONFIG'] = fixture_config.path()
with tempfile.TemporaryDirectory() as tmp:
    os.environ['KIT_WORK'] = tmp
    loader = importlib.machinery.SourceFileLoader('board_links', str(ROOT / 'bin/pr-chain-board'))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(board)
    repo = Path(tmp) / 'repo'
    repo.mkdir()
    def git(*args):
        return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True)
    git('init', '-q')
    git('config', 'user.email', 'test@example.invalid')
    git('config', 'user.name', 'Test')
    (repo / 'file').write_text('initial')
    git('add', 'file')
    git('commit', '-qm', 'initial')
    git('update-ref', 'refs/remotes/origin/main', 'HEAD')
    board.CHECKOUT = repo
    pr = {'number': 1, 'title': 'Example', 'url': 'https://example.invalid/pull/1', 'state': 'OPEN', 'isDraft': False,
              'headRefName': 'feature', 'baseRefName': 'main', 'headRefOid': 'abc', 'createdAt': '', 'updatedAt': '',
              'additions': 0, 'deletions': 0, 'changedFiles': 0, 'body': '', 'closingIssuesReferences': []}
    def fake_gh(key, ttl, args, fresh=False):
        data = pr if key.startswith('pr:') else []
        board.gh_cache[key] = (time.time(), data)
        return data
    board.gh_json = fake_gh
    pr['body'] = 'Refs #42'
    assert [i['n'] for i in board.pr_detail(1)['issues']] == [42], 'Refs-only PR must show its issue'
    pr['body'] = ''
    detail = board.pr_detail(1)
    assert detail['issue_gate'] is False, 'ungated repo should not require an issue link'
    assert detail['issues'] == []
    (repo / 'scripts').mkdir()
    (repo / 'scripts/pr_gates_dod.py').write_text('')
    git('add', 'scripts/pr_gates_dod.py')
    git('commit', '-qm', 'gate')
    git('update-ref', 'refs/remotes/origin/main', 'HEAD')
    assert board.pr_detail(1)['issue_gate'] is True
    pr['body'] = 'Refs #42\nfixes #43\nCloses #44\nRefs #42'
    pr['closingIssuesReferences'] = [{'number': 44, 'url': 'https://example.invalid/issues/44'}]
    detail = board.pr_detail(1)
    assert [i['n'] for i in detail['issues']] == [44, 42, 43]
    pr['closingIssuesReferences'] = []
    pr['body'] = 'Fix #42; Fixed #43; Closed #44; References #45; Ref #46'
    assert [i['n'] for i in board.pr_detail(1)['issues']] == [42, 43, 44, 45, 46], 'all gate-accepted reference forms must show their issues'
    pr['body'] = 'Fixing #42; Relates #43'
    assert board.pr_detail(1)['issues'] == [], 'unsupported reference words must not be linked'
    pr['body'] = None
    pr['closingIssuesReferences'] = []
    assert board.pr_detail(1)['issues'] == []
print('PASS: board issue links')
