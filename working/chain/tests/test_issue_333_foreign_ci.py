"""Foreign-platform test failures should reach a fixer with their traceback."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ForeignCi(unittest.TestCase):
    def test_default_chain_hands_readable_failure_to_fixer(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp,
                              PR_CHAIN_WT_ROOT=str(Path(tmp) / 'wt'))
            os.environ.pop('PR_CHAIN_ENGINE', None)
            loader = importlib.machinery.SourceFileLoader('issue333', str(ROOT / 'bin/pr-chain'))
            pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
            loader.exec_module(pc)
            fixture_config.start_at_pr_steps()  # runs begin at the per-PR steps, not at the GitHub pick steps
            pc.DRY = False
            pc.CHECKS = ('ci/tests',)
            pc.OUR_AUTHORS = ['owner']
            pc.batch_pr_reason = lambda *_: None
            pc.pr_info = lambda *_, **__: {'state': 'OPEN', 'author': {'login': 'owner'}, 'files': [], 'headRefName': 'topic'}
            pc.branch_head = lambda *_: 'a' * 40
            pc.claim = lambda *_: True
            pc.set_state = lambda *_, **__: None
            pc.chain_label = lambda *_: None
            pc.log = lambda *_: None
            pc.ledger = lambda **_: None
            pc.fold_or_red = lambda *_, **__: 'a' * 40
            pc.fetch = lambda *_: 'b' * 40
            pc.contains_main = lambda *_: True
            pc.ci_red = lambda *_: [{'name': 'ci/tests', 'detailsUrl': 'https://example.test/runs/1/job/2'}]
            pc.foreign_platform_ci_failures = lambda *_: ['tests (macOS)']
            pc.sh = lambda *_args, **_kwargs: types.SimpleNamespace(returncode=0, stdout=(
                'Traceback (most recent call last):\n  File "tests/test_path.py", line 3, in test_path\n'
                'AssertionError: /var != /private/var\nFAILED tests/test_path.py::test_path\n'))
            pc.main_flake_rerun = lambda *_: False
            pc.die = lambda _pr, status, why: (status, why)
            seen = []

            def capture(_pr, _rnd, _model, vp, *_args, **_kwargs):
                seen.append(vp.read_text())
                raise RuntimeError('fixer stops the run here')
            pc.fix = capture
            state = pc.run_chain(1, types.SimpleNamespace(max_rounds=4, vision_ok=False, fix_model='test'))
            self.assertEqual(state, 'RECOVERY-RETRY')  # the shared engine ends a run whose step raised, safely
            self.assertEqual(len(seen), 1, 'the fixer is called once')
            self.assertIn('Traceback', seen[0])
            self.assertIn('cannot run', seen[0])
            self.assertIn('platform difference', seen[0])


if __name__ == '__main__':
    unittest.main()
