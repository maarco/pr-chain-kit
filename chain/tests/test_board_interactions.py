"""Board actions are explicit argv commands; activity reports actual event times."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime

root = pathlib.Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory() as tmp:
    base = pathlib.Path(tmp)
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(base / 'work'),
                      PR_CHAIN_WT_ROOT=str(base / 'wt'))
    loader = importlib.machinery.SourceFileLoader('board_interactions', str(root / 'bin/pr-chain-board'))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(board)
    board.CONF.checkout = base
    marker = base / 'result'
    program = base / 'action.py'
    program.write_text('import pathlib,sys\npathlib.Path(sys.argv[1]).write_text(sys.argv[2])\nprint("done")\n')
    board.CONF.board_actions = [
        {'id': 'tag', 'label': 'Prepare release', 'scope': 'pr', 'argv': [sys.executable, str(program), str(marker), '{pr}']},
        {'id': 'bad', 'label': 'Bad', 'scope': 'pr', 'argv': ['echo', 'prefix-{pr}']},
    ]
    assert [x['id'] for x in board.board_actions.catalog(board.CONF.board_actions)] == ['pick', 'run', 'land', 'build', 'accept', 'tag']
    assert board.board_actions.command(board.CONF.board_actions, 'land', 103, '/chain', sys.executable)[1][-3:] == ['land', '103', '--land']
    assert board.board_actions.command(board.CONF.board_actions, 'pick', None, '/chain', sys.executable)[1][-2:] == ['pick', '--all']
    assert board.board_actions.command(board.CONF.board_actions, 'run', 103, '/chain', sys.executable)[1][-2:] == ['run', '103']
    assert board.board_actions.command(board.CONF.board_actions, 'build', 7, '/chain', sys.executable)[1][-2:] == ['issue', '7']
    for name, number in [('unknown', None), ('run', -1), ('run', True), ('pick', 5), ('bad', 1)]:
        try:
            board.start_action(name, number)
        except ValueError:
            pass
        else:
            raise AssertionError((name, number))
    started = board.start_action('tag', 103)
    deadline = time.monotonic() + 120
    while board.action_jobs[started['id']]['status'] == 'running' and time.monotonic() < deadline:
        time.sleep(.02)
    job = board.action_jobs[started['id']]
    assert job['status'] == 'finished' and job['exit_code'] == 0, job
    assert marker.read_text() == '103' and 'done' in job['output']
    server = board.BoardHTTPServer(('127.0.0.1', 0), board.H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/api/actions'
    payload = json.dumps({'action': 'tag', 'number': 104}).encode()
    try:
        base_url = f'http://127.0.0.1:{server.server_port}'
        with urllib.request.urlopen(base_url + '/cache.js', timeout=120) as response:
            cache_script = response.read().decode()
        assert '__BOARD_REPO_SCOPE__' not in cache_script and json.dumps(board.CONF.slug) in cache_script
        with urllib.request.urlopen(base_url + '/actions.js', timeout=120) as response:
            action_script = response.read().decode()
        renderer = """
const vm = require('node:vm');
const context = {
  window: {},
  document: {addEventListener() {}},
  fetch: async () => ({json: async () => [
    {id: 'run', label: 'Run chain', scope: 'pr', help: 'Run it'},
    {id: 'land', label: 'Land PR', scope: 'pr', help: 'Land it'},
    {id: 'build', label: 'Build issue', scope: 'issue', help: 'Build it'}
  ]})
};
vm.runInNewContext(require('node:fs').readFileSync(0, 'utf8'), context);
context.window.BoardActions.load().then(() => {
  console.log(context.window.BoardActions.buttons('pr', 541));
  console.log(context.window.BoardActions.buttons('issue', 42));
});
"""
        action_markup = subprocess.run(
            ['node', '-e', renderer], input=action_script, capture_output=True, check=True, text=True
        ).stdout
        for label in ('Run chain', 'Land PR', 'Build issue'):
            assert f'<span>{label}</span>' in action_markup, action_markup
        bad = urllib.request.Request(url, data=payload, headers={'Content-Type': 'application/json', 'Origin': 'https://evil.example'})
        try:
            urllib.request.urlopen(bad, timeout=120)
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
        else:
            raise AssertionError('cross-origin action was accepted')
        good = urllib.request.Request(url, data=payload, headers={'Content-Type': 'application/json', 'Origin': f'http://127.0.0.1:{server.server_port}'})
        with urllib.request.urlopen(good, timeout=120) as response:
            run = json.load(response)
        deadline = time.monotonic() + 120
        while board.action_jobs[run['id']]['status'] == 'running' and time.monotonic() < deadline:
            time.sleep(.02)
        assert board.action_jobs[run['id']]['status'] == 'finished'
        assert marker.read_text() == '104'
    finally:
        server.shutdown()
        server.server_close()
    now = datetime(2026, 12, 1, 12, tzinfo=UTC).timestamp()
    def stamp(seconds):
        return datetime.fromtimestamp(now - seconds, UTC).isoformat()
    board._full_ledger = lambda: [None, {'stage': 'issue-start', 'issue': 3, 'ts': stamp(1900)},
                                  {'stage': 'agent', 'role': 'build', 'pr': 'i3', 'secs': 200, 'ts': stamp(1000)},
                                  {'stage': 'agent', 'role': 'build', 'pr': 'i4', 'secs': 600, 'ts': stamp(4000)},
                                  {'stage': 'end', 'pr': 7, 'ts': stamp(4800)},
                                  {'stage': 'end', 'pr': 8, 'ts': stamp(25 * 3600)}]
    board.gh_json = lambda *a, **kw: [{'number': 1, 'mergedAt': stamp(1800)}, {'number': 2, 'mergedAt': stamp(25 * 3600)}]
    activity = board.activity_view(now)
    assert sum(x['merged'] for x in activity['hours']) == 1
    assert sum(x['issues_started'] for x in activity['hours']) == 2
    assert sum(x['issues_estimated'] for x in activity['hours']) == 1
    assert sum(x['pr_runs'] for x in activity['hours']) == 1
    assert activity['hours'][-1]['merged'] == activity['hours'][-1]['issues_started'] == 1
    assert activity['hours'][-2]['pr_runs'] == 1
    assert activity['hours'][-2]['issues_estimated'] == 1
    board.gh_json = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('offline'))
    assert board.activity_view(now)['merges_available'] is False
print('board actions and activity: PASS')
