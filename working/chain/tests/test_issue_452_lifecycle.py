"""Exercise the issue verification transition without contacting GitHub."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ['PR_CHAIN_CONFIG'] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader('pc_452_lifecycle', str(ROOT / 'bin/pr-chain'))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


def test_reproduced_build_receives_evidence_and_current_claim_is_checked(tmp_path):
    checks = []
    owner = SimpleNamespace(kind='issue', number=452, supervisor=SimpleNamespace(assert_owned=lambda: checks.append('owned'), checkpoint_now=lambda: SimpleNamespace(status='confirmed')))
    verdict = {'result': 'REPRODUCED', 'commit': 'a' * 40, 'command': 'pytest t.py',
               'runs': 20, 'passed': 19, 'failed': 1, 'output': 'assertion failed'}
    with patch.object(pc, 'current_shared_owner', return_value=owner), \
         patch.object(pc, 'verify_issue_reproduction', return_value=verdict), \
         patch.object(pc, 'issue_set') as state:
        result = pc.handle_unreproduced_issue(452, SimpleNamespace(), tmp_path, 'a' * 40, 'builder report', 1)
    assert result['result'] == 'REPRODUCED'
    assert checks and state.call_args.kwargs['verification']['result'] == 'REPRODUCED'


def test_inconclusive_never_labels_or_claims_not_reproduced(tmp_path):
    owner = SimpleNamespace(kind='issue', number=452, supervisor=SimpleNamespace(assert_owned=lambda: None, checkpoint_now=lambda: SimpleNamespace(status='confirmed')))
    with patch.object(pc, 'current_shared_owner', return_value=owner), \
         patch.object(pc, 'verify_issue_reproduction', return_value={'result': 'INCONCLUSIVE'}), \
         patch.object(pc, 'issue_set'), patch.object(pc, 'sh') as shell:
        result = pc.handle_unreproduced_issue(452, SimpleNamespace(), tmp_path, 'a' * 40, 'builder report', 1)
    assert result['result'] == 'INCONCLUSIVE'
    shell.assert_not_called()


def test_lost_owner_blocks_verification_state_write(tmp_path):
    owner = SimpleNamespace(kind='issue', number=452, supervisor=SimpleNamespace(assert_owned=lambda: (_ for _ in ()).throw(RuntimeError('lost'))))
    with patch.object(pc, 'current_shared_owner', return_value=owner), \
         patch.object(pc, 'issue_set') as state:
        try:
            pc.handle_unreproduced_issue(452, SimpleNamespace(), tmp_path, 'a' * 40, 'builder report', 1)
        except RuntimeError:
            pass
        else:
            raise AssertionError('lost ownership must stop the transition')
    state.assert_not_called()


def test_builder_calls_verifier_before_failure_and_reruns_when_reproduced(tmp_path):
    import subprocess
    owner = SimpleNamespace(kind='issue', number=452, supervisor=None,
                            snapshot=SimpleNamespace(record=SimpleNamespace(owned_branch_ref='refs/heads/fix/issue-452-test')))
    issue_dir = tmp_path / 'issue'
    issue_dir.mkdir()
    wt = tmp_path / 'wt'
    calls = []
    def shell(*args, **kwargs):
        return subprocess.CompletedProcess(args, 0, 'a' * 40 + '\n' if 'rev-parse' in args else '', '')
    def agent(role, model, brief, cwd, outdir, key):
        calls.append((role, Path(brief).read_text()))
        (outdir / 'build-report.md').write_text('BLOCKED cannot reproduce\n')
        return {'rc': 0, 'secs': 61}
    verdict = {'result': 'REPRODUCED', 'commit': 'a' * 40, 'command': 'pytest t.py',
               'runs': 20, 'passed': 19, 'failed': 1, 'output': 'failed'}
    with patch.multiple(pc, STOPFILE=tmp_path/'STOP', NO_BUILD=tmp_path/'NO-BUILD',
         WORK=tmp_path, WT_ROOT=tmp_path, CHECKOUT=tmp_path, LEDGER=tmp_path/'ledger',
         DRY=False, gh_json=lambda *args: [] if args[:2] == ('pr', 'list') else
         {'number':452, 'title':'example', 'body':'example', 'state':'OPEN'},
         sh=shell, current_shared_owner=lambda: owner, issue_dir=lambda n: issue_dir,
         wt_for=lambda d: wt, make_wt=lambda path, *a, **kw: path.mkdir(),
         drop_wt=lambda path: None, preflight_issue=lambda *a, **kw:'build',
         run_agent=agent, render=lambda *a, **kw:'build brief', ledger=lambda **kw:None,
         verify_issue_reproduction=lambda *a: verdict,
         issue_end=lambda n, status, why, **kw:status), patch.object(pc.CFG, 'budgets', {'enabled': False}):
        assert pc.build_issue(452, SimpleNamespace(build_model='fixture')) == 'BUILD-FAILED'
    assert [x[0] for x in calls] == ['build', 'build']
    assert 'Independent reproduction' in calls[1][1]


def test_verifier_counts_controller_runs_and_rejects_sensitive_reports(tmp_path):
    import json
    import sys
    from contextlib import contextmanager

    import shared_worker
    issue = tmp_path / 'issue'
    issue.mkdir()
    (issue / 'issue.md').write_text('# #452: example\n\nRun test_flaky.py\n')
    owner = SimpleNamespace(kind='issue', number=452, supervisor=None)
    calls = []
    @contextmanager
    def sandbox(argv, workspace, env, **kwargs):
        assert kwargs['backend'] == 'bwrap' and kwargs['network'] is False
        calls.append(list(argv))
        yield SimpleNamespace(argv=[sys.executable, '-c', "print('1 passed')"], cwd=str(tmp_path), env={})
    def review(role, model, brief, cwd, outdir, key):
        (outdir / 'decision.json').write_text(json.dumps({
            'result':'NOT REPRODUCED', 'commit':'a'*40, 'test_named':True,
            'test_argv':['pytest', 'test_flaky.py'], 'command':'python3 test_flaky.py',
            'output':'passed', 'runs':999, 'passed':999, 'failed':0}))
        return {'rc':0}
    config = {'workflow':{'nodes':{'shared_build':{'settings':{'reproduction':{'test_runs':3}}}}}}
    with patch.multiple(pc, WT_ROOT=tmp_path, CHECKOUT=tmp_path,
        STOPFILE=tmp_path/'STOP', NO_BUILD=tmp_path/'NO-BUILD',
        current_shared_owner=lambda:owner, run_agent=review,
        shared_active_worker=lambda:(None, None), _set_shared_active_worker=lambda *a:None,
        sh=lambda *a, **kw:SimpleNamespace(stdout='a'*40+' refs/heads/main\n'),
        gh_json=lambda *a: {'number':452, 'title':'example', 'body':'Run test_flaky.py', 'state':'OPEN'},
        drop_wt=lambda *a:None), \
        patch.object(pc.config, 'SHARED_CONFIG', config), patch.object(pc.CFG, 'runner', {'type':'local'}), \
        patch.object(shared_worker, 'isolated_command', sandbox):
        result = pc.verify_issue_reproduction(452, SimpleNamespace(build_model='fixture'), issue, 'a'*40, 'attempted test', 1)
        assert result['result'] == 'NOT REPRODUCED'
        assert (result['runs'], result['passed']) == (3, 3)
        assert len(calls) == 3
        result = pc.verify_issue_reproduction(452, SimpleNamespace(build_model='fixture'), issue, 'a'*40,
                                               'token=abcdabcdabcdabcd', 2)
        assert result['result'] == 'INCONCLUSIVE'
        assert len(calls) == 3


def test_handoff_is_scrubbed_and_idempotent(tmp_path):
    import json
    import subprocess
    issue = tmp_path / 'issues' / '452'
    issue.mkdir(parents=True)
    (issue / 'STATE.json').write_text('{}')
    writes = []
    def command(*args, **kwargs):
        writes.append(args)
        return subprocess.CompletedProcess(args, 0, '', '')
    st = {'branch':'fix/issue-452', 'base':'a'*40,
          'reproduction_report':'command: pytest test_x.py\npassword=abcdabcdabcdabcd',
          'verification':{'result':'NOT REPRODUCED', 'attempt':1, 'runs':20, 'passed':20, 'failed':0,
                          'command':'pytest test_x.py', 'output':'1 passed'}}
    with patch.multiple(pc, WORK=tmp_path, WT_ROOT=tmp_path/'wt', CHECKOUT=tmp_path/'checkout',
                        DRY=False, sh=command, ledger=lambda **kw: None):
        assert pc.post_issue_handoff_comment(452, 'building', 'BUILD-FAILED', 'not reproduced', st) is True
        st['posted'] = json.loads((issue/'STATE.json').read_text())['posted']
        assert pc.post_issue_handoff_comment(452, 'building', 'BUILD-FAILED', 'not reproduced', st) is True
    assert len(writes) == 1
    body = writes[0][writes[0].index('--body')+1]
    assert 'abcdabcdabcdabcd' not in body and '[redacted]' in body
    assert '20 passed' in body


def test_builder_inconclusive_never_labels_or_closes(tmp_path):
    import subprocess
    owner = SimpleNamespace(kind='issue', number=452, supervisor=None,
                            snapshot=SimpleNamespace(record=SimpleNamespace(owned_branch_ref='refs/heads/fix/issue-452-test')))
    issue_dir = tmp_path / 'issue'
    issue_dir.mkdir()
    commands = []
    def shell(*args, **kwargs):
        commands.append(args)
        return subprocess.CompletedProcess(args, 0, 'a' * 40 + '\n' if 'rev-parse' in args else '', '')
    def agent(role, model, brief, cwd, outdir, key):
        (outdir / 'build-report.md').write_text('BLOCKED cannot reproduce\n')
        return {'rc': 0, 'secs': 61}
    with patch.multiple(pc, STOPFILE=tmp_path/'STOP', NO_BUILD=tmp_path/'NO-BUILD',
         WORK=tmp_path, WT_ROOT=tmp_path, CHECKOUT=tmp_path, LEDGER=tmp_path/'ledger',
         DRY=False, gh_json=lambda *args: [] if args[:2] == ('pr', 'list') else
         {'number':452, 'title':'example', 'body':'example', 'state':'OPEN'},
         sh=shell, current_shared_owner=lambda: owner, issue_dir=lambda n: issue_dir,
         wt_for=lambda d: tmp_path/'wt', make_wt=lambda path, *a, **kw:path.mkdir(),
         drop_wt=lambda path:None, preflight_issue=lambda *a, **kw:'build',
         run_agent=agent, render=lambda *a, **kw:'build brief', ledger=lambda **kw:None,
         verify_issue_reproduction=lambda *a:{'result':'INCONCLUSIVE'},
         issue_end=lambda n, status, why, **kw:status), patch.object(pc.CFG, 'budgets', {'enabled': False}):
        assert pc.build_issue(452, SimpleNamespace(build_model='fixture')) == 'BUILD-ERROR'
    assert not any(cmd[:3] in (('gh', 'issue', 'edit'), ('gh', 'issue', 'close')) for cmd in commands)


def test_failed_handoff_never_closes_verified_issue(tmp_path):
    import subprocess
    owner = SimpleNamespace(kind='issue', number=452, supervisor=None,
                            snapshot=SimpleNamespace(record=SimpleNamespace(owned_branch_ref='refs/heads/fix/issue-452-test')))
    issue_dir = tmp_path / 'issues' / '452'
    issue_dir.mkdir(parents=True)
    commands = []
    def shell(*args, **kwargs):
        commands.append(args)
        if args[:3] == ('gh', 'issue', 'comment'):
            return subprocess.CompletedProcess(args, 1, '', 'publication failed')
        return subprocess.CompletedProcess(args, 0, 'a' * 40 + '\n' if 'rev-parse' in args else '', '')
    def agent(role, model, brief, cwd, outdir, key):
        (outdir / 'build-report.md').write_text('BLOCKED cannot reproduce\n')
        return {'rc': 0, 'secs': 61}
    verdict = {'result':'NOT REPRODUCED', 'commit':'a'*40, 'command':'pytest test_x.py',
               'output':'1 passed', 'runs':20, 'passed':20, 'failed':0}
    workflow = {'workflow':{'nodes':{'shared_build':{'settings':{'reproduction':{'close_if_not_reproduced':True}}}}}}
    with patch.multiple(pc, STOPFILE=tmp_path/'STOP', NO_BUILD=tmp_path/'NO-BUILD',
         WORK=tmp_path, WT_ROOT=tmp_path, CHECKOUT=tmp_path, LEDGER=tmp_path/'ledger',
         DRY=False, gh_json=lambda *args: [] if args[:2] == ('pr', 'list') else
         {'number':452, 'title':'example', 'body':'example', 'state':'OPEN'},
         sh=shell, current_shared_owner=lambda:owner, issue_dir=lambda n:issue_dir,
         wt_for=lambda d:tmp_path/'wt', make_wt=lambda path,*a,**kw:path.mkdir(),
         drop_wt=lambda path:None, preflight_issue=lambda *a,**kw:'build',
         run_agent=agent, render=lambda *a,**kw:'build brief', ledger=lambda **kw:None,
         verify_issue_reproduction=lambda *a:verdict), patch.object(pc.CFG, 'budgets', {'enabled':False}), \
         patch.object(pc.config, 'SHARED_CONFIG', workflow):
        try:
            pc.build_issue(452, SimpleNamespace(build_model='fixture'))
        except RuntimeError as exc:
            assert 'handoff publication' in str(exc)
        else:
            raise AssertionError('unconfirmed handoff must remain retryable')
    assert any(cmd[:3] == ('gh', 'issue', 'edit') for cmd in commands)
    assert not any(cmd[:3] == ('gh', 'issue', 'close') for cmd in commands)


if __name__ == '__main__':
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        test_reproduced_build_receives_evidence_and_current_claim_is_checked(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_inconclusive_never_labels_or_claims_not_reproduced(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_lost_owner_blocks_verification_state_write(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_builder_calls_verifier_before_failure_and_reruns_when_reproduced(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_verifier_counts_controller_runs_and_rejects_sensitive_reports(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_handoff_is_scrubbed_and_idempotent(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_builder_inconclusive_never_labels_or_closes(Path(tmp))
    with tempfile.TemporaryDirectory() as tmp:
        test_failed_handoff_never_closes_verified_issue(Path(tmp))
    print('issue 452 lifecycle checks passed')
