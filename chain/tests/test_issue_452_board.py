"""Verification summary is visible in the issue detail API."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
os.environ['PR_CHAIN_CONFIG'] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader('board_452', str(ROOT / 'bin/pr-chain-board'))
board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(board)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        board.WORK = Path(tmp)
        state = board.WORK / 'issues/452/STATE.json'
        state.parent.mkdir(parents=True)
        state.write_text(json.dumps({'status':'BUILD-FAILED', 'verification':
            {'result':'NOT REPRODUCED', 'attempt':2, 'runs':20, 'passed':20, 'failed':0}}))
        summary = board.issue_chain(452)['verification']
        assert summary['result'] == 'NOT REPRODUCED' and summary['attempt'] == 2
        page = (ROOT / 'chain/board/issues.html').read_text()
        assert "kv('Verification'" in page
    print('issue verification board checks passed')

if __name__ == '__main__':
    main()
