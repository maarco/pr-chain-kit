"""Failed issue builds stay searchable and show the chain's retry policy."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
from unittest.mock import patch

import fixture_config

root = pathlib.Path(__file__).resolve().parents[2]
node = shutil.which('node')
if node:
    subprocess.run([node, str(pathlib.Path(__file__).with_suffix('.mjs'))], check=True)
else:
    raise RuntimeError('node is required for the board rendering test')

with tempfile.TemporaryDirectory() as tmp:
    work = pathlib.Path(tmp)
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.make(), KIT_WORK=str(work), PR_CHAIN_WT_ROOT=str(work / 'wt'))
    loader = importlib.machinery.SourceFileLoader('board_issue_446', str(root / 'bin/pr-chain-board'))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(board)
    board.WORK = work
    now = time.time()
    old = time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(now - 3600))
    base = 'a' * 40
    states = {
        101: {'status': 'BUILD-FAILED', 'why': 'builder said: BLOCKED cannot reproduce', 'base': base, 'updated': old, 'issue_fingerprint': 'stored', 'reconsiderations': 0},
        102: {'status': 'BUILD-FAILED', 'why': 'builder said: BLOCKED cannot reproduce', 'base': base, 'updated': old, 'reconsiderations': 0},
        103: {'status': 'BUILD-FAILED', 'why': 'builder said: ruff check failed', 'base': base, 'updated': old, 'issue_fingerprint': 'stored', 'reconsiderations': 0},
    }
    for number, state in states.items():
        path = work / 'issues' / str(number) / 'STATE.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(state))

    fingerprinted = board.issue_chain(101)
    legacy = board.issue_chain(102)
    ruff = board.issue_chain(103)
    assert fingerprinted['retry']['on_issue_edit'] and fingerprinted['retry']['retries_left'] == 2 and fingerprinted['retry']['edit_scope'] == 'text', fingerprinted
    assert legacy['retry']['on_issue_edit'] and legacy['retry']['on_main_change'] and legacy['retry']['main_change_hours'] == 24 and legacy['retry']['edit_scope'] == 'any_update', legacy
    at = time.time()
    older = {'status': 'BUILD-FAILED', 'why': 'builder said: BLOCKED cannot reproduce',
             'updated': time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(at - 36 * 3600)), 'reconsiderations': 0}
    policy_pc = board._chain_mod()
    with patch.object(policy_pc, 'LEGACY_RECONSIDER_WINDOW', 48 * 3600):
        tuned = policy_pc.issue_retry_policy(older, at)
    assert tuned['on_main_change'] and tuned['main_change_hours'] == 48, tuned
    assert ruff['retry']['on_issue_edit'] and ruff['retry']['edit_scope'] == 'text' and not ruff['retry']['on_main_change'], ruff
    row = board.issue_row({'number': 103, 'title': 'Ruff failure', 'state': 'OPEN', 'labels': [], 'assignees': []})
    assert row['chain'] == 'BUILD-FAILED' and row['chain_why'] == states[103]['why'], row

    # A retry-policy error must keep the recorded build status; only the retry guidance is lost.
    no_report = {'status': 'BUILD-FAILED', 'why': 'builder said: NO-REPORT', 'base': base, 'updated': old}
    path = work / 'issues' / '104' / 'STATE.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(no_report))
    pc = board._chain_mod()
    pc.WORK = work
    history = [(104, {'secs': 30}, {'status': 'BUILD-FAILED', 'why': 'builder said: NO-REPORT'})]
    with patch.object(pc, 'build_history', return_value=history), patch.object(pc, 'issue_retry_policy', side_effect=RuntimeError('policy broke')):
        broken = board.issue_chain(104)
    assert broken is not None and broken['status'] == 'BUILD-FAILED' and broken['retry'] is None, broken

    # An unreadable build report (bad bytes) still yields the status and a real policy, not None.
    (work / 'issues' / '104' / 'build-report.md').write_bytes(b'\xff\xfe not utf-8')
    with patch.object(pc, 'build_history', return_value=history):
        unreadable = board.issue_chain(104)
    assert unreadable is not None and unreadable['status'] == 'BUILD-FAILED', unreadable
    assert unreadable['retry'] is not None and unreadable['retry']['auto_retry'] is False, unreadable

print('PASS: board API includes failed-build reasons and retry policy')
