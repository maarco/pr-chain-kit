"""Loading the tuning regression tests must not alter shared test-process configuration."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class TuningTestImportIsolation(unittest.TestCase):
    def test_importing_tuning_tests_leaves_process_config_untouched(self):
        code = f"""
import os, sys
sys.path.insert(0, {str(ROOT / 'chain/tests')!r})
sys.path.insert(0, {str(ROOT / 'chain')!r})
import config
before_path = os.environ.get('PR_CHAIN_CONFIG')
before_cfg = config.CFG
before_configured = config.CONFIGURED
import test_issue_727_tuning
assert os.environ.get('PR_CHAIN_CONFIG') == before_path, 'PR_CHAIN_CONFIG leaked from test import'
assert config.CFG is before_cfg, 'config.CFG was replaced by test import'
assert config.CONFIGURED is before_configured, 'configuration was activated by test import'
"""
        env = os.environ.copy()
        env.pop("PR_CHAIN_CONFIG", None)
        env.pop("KIT_WORK", None)
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
