"""Foreign CI holds when evidence is missing or a pushed fix still fails."""
import fixture_config  # noqa: E402,I001
import importlib
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'chain'))
chain_steps = importlib.import_module('chain_steps')


class ForeignEdges(unittest.TestCase):
    def test_hold_and_flow_routing(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp,
                              PR_CHAIN_WT_ROOT=str(Path(tmp) / 'wt'))
            loader = importlib.machinery.SourceFileLoader('issue333edges', str(ROOT / 'bin/pr-chain'))
            pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
            loader.exec_module(pc)
            job = {'name': 'ci/tests', 'detailsUrl': 'https://example.test/runs/1/job/2'}
            foreign = ['tests (macOS)']
            pc.DRY = False
            pc.CHECKS = ('ci/tests',)
            pc.DRIFT_TRIES = 3
            pc.FoldResource = type('FoldResource', (Exception,), {})
            pc.FoldRed = type('FoldRed', (Exception,), {})
            pc.fold_or_red = lambda _pr, **_kwargs: 'a' * 40
            pc.fetch = lambda _info: 'b' * 40
            pc.contains_main = lambda *_: True
            pc.base_remote_ref = lambda: 'origin/main'
            pc.ci_red = lambda *_: [job]
            pc.foreign_platform_ci_failures = lambda *_: foreign
            pc.pr_info = lambda *_args, **_kwargs: {}
            pc.branch_head = lambda *_: 'a' * 40
            pc.ledger = lambda **_: None
            pc.log = lambda *_: None
            pc.set_state = lambda *_, **__: None
            pc.sh = lambda *_args, **_kwargs: types.SimpleNamespace(returncode=0, stdout='runner cancelled')
            ctx = types.SimpleNamespace(pc=pc, pr=333, counts={'rounds': 1})
            self.assertEqual(chain_steps.ci_red(ctx, {}), 'platform_hold')
            log = ('Traceback (most recent call last):\n  File "tests/test_x.py", line 1\n'
                   'AssertionError: paths differ\nFAILED tests/test_x.py::test_path\n')
            pc.sh = lambda *_args, **_kwargs: types.SimpleNamespace(returncode=0, stdout=log)
            self.assertEqual(chain_steps.ci_red(ctx, {}), 'red')
            self.assertIn('AssertionError: paths differ', ctx.vp.read_text())
            state = pc.state_path(333)
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text(json.dumps({'foreign_ci_fix': {'head': 'a' * 40, 'jobs': foreign}}))
            self.assertEqual(chain_steps.ci_red(ctx, {}), 'platform_hold')
            state.write_text(json.dumps({'foreign_ci_fix': {'head': 'b' * 40, 'jobs': foreign}}))
            self.assertEqual(chain_steps.ci_red(ctx, {}), 'red')
            self.assertTrue(pc.foreign_ci_hold(333, 'a' * 40, [{}], foreign))


if __name__ == '__main__':
    unittest.main()
