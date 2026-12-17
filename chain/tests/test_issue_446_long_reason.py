"""The Issues list can search the full saved failure reason."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import tempfile

root = pathlib.Path(__file__).resolve().parents[2]
os.environ.update(
    PR_CHAIN_CONFIG=str(root / 'chain/tests/test-config.toml'),
    KIT_WORK=tempfile.mkdtemp(),
)
os.environ['PR_CHAIN_WT_ROOT'] = str(pathlib.Path(os.environ['KIT_WORK']) / 'wt')
loader = importlib.machinery.SourceFileLoader('board_issue_446_long_reason', str(root / 'bin/pr-chain-board'))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(board)

reason = 'builder said: ' + ('x' * 330) + ' UNIQUE_TAIL_MARKER'
with tempfile.TemporaryDirectory() as tmp:
    work = pathlib.Path(tmp)
    board.WORK = work
    state = work / 'issues' / '77' / 'STATE.json'
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({'status': 'BUILD-FAILED', 'why': reason}))
    row = board.issue_row({'number': 77, 'title': 'Long failure', 'state': 'OPEN', 'labels': [], 'assignees': []})
    assert row['chain_why'] == reason, f"search reason clipped to {len(row['chain_why'])} characters"

print('PASS: issue list retains the complete saved build failure reason for search')
