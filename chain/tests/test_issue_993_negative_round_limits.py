"""CLI limit arguments below -1 must be rejected before a PR run starts."""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("prchain_issue_993", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class NegativeLimitCliTests(unittest.TestCase):
    def test_values_below_minus_one_fail_before_locking_a_pr(self):
        for flag in ("max-rounds", "max-audits", "max-ui"):
            with self.subTest(flag=flag):
                stderr = io.StringIO()
                stdout = io.StringIO()
                with patch.object(sys, "argv", ["pr-chain", "run", "42", f"--{flag}", "-2"]), \
                        patch.object(pc, "resolve_cmd", side_effect=lambda model: model), \
                        patch.object(pc, "with_lock") as with_lock, \
                        contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(stdout):
                    with self.assertRaises(SystemExit) as raised:
                        pc.main()

                self.assertEqual(raised.exception.code, 2)
                self.assertIn(f"argument --{flag}: must be -1 or zero or greater", stderr.getvalue())
                self.assertEqual(stdout.getvalue(), "")
                with_lock.assert_not_called()

    def test_minus_one_remains_valid_for_all_limits(self):
        stdout = io.StringIO()
        argv = [
            "pr-chain", "run", "42",
            "--max-rounds", "-1", "--max-audits", "-1", "--max-ui", "-1",
        ]
        with patch.object(sys, "argv", argv), \
                patch.object(pc, "resolve_cmd", side_effect=lambda model: model), \
                patch.object(pc, "with_lock", return_value="parsed") as with_lock, \
                contextlib.redirect_stdout(stdout):
            pc.main()

        with_lock.assert_called_once()
        self.assertIn("RESULT: parsed", stdout.getvalue())


if __name__ == "__main__":
    raise SystemExit(unittest.main())
