"""Only landing addenda need the landing-audit CI preflight."""
import importlib.machinery
import importlib.util
import os
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import fixture_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
SCRATCH = tempfile.TemporaryDirectory(prefix="pr-chain-cover-ci-scope-")
unittest.addModuleCleanup(SCRATCH.cleanup)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(pathlib.Path(SCRATCH.name) / "work")
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("prchain_cover_ci_scope", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_cover_ci_scope", loader))
sys.modules["prchain_cover_ci_scope"] = pc
loader.exec_module(pc)

HEAD, MOVED = "a" * 40, "b" * 40


class CoverMovedHeadCiScopeTest(unittest.TestCase):
    def cover(self, tag):
        calls = []
        info = {"headRefOid": MOVED}

        def review(*_args, **kwargs):
            calls.append(kwargs)
            return "PASS", None, MOVED

        with patch.object(pc, "pr_info", return_value=info), patch.object(pc, "fetch"), \
                patch.object(pc, "branch_head", return_value=MOVED), patch.object(pc, "main_only_move", return_value=True), \
                patch.object(pc, "review", side_effect=review), patch.object(pc, "ledger"), patch.object(pc, "log"):
            result = pc.cover_moved_head(1, SimpleNamespace(addendum_model="fixture", no_post=True), HEAD, tag, HEAD)
        return result, calls

    def test_ordinary_carried_addendum_does_not_get_landing_ci_gate(self):
        result, calls = self.cover("2c")
        self.assertEqual(result[0], "PASS")
        self.assertFalse(calls[0]["require_ci"])

    def test_landing_addendum_gets_landing_ci_gate(self):
        _result, calls = self.cover("land1")
        self.assertTrue(calls[0]["require_ci"])


if __name__ == "__main__":
    unittest.main()
