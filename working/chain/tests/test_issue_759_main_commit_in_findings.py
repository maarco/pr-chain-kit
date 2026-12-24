"""A CI finding identifies the main commit present in the checked PR head."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
MAIN = "c" * 40


class MainCommitInFindings(unittest.TestCase):
    def test_finding_names_main_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(work),
                              PR_CHAIN_WT_ROOT=str(Path(tmp) / "wt"))
            source = ROOT / "bin" / "pr-chain"
            loader = importlib.machinery.SourceFileLoader("issue759main", str(source))
            pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
            loader.exec_module(pc)
            pc.WORK = work
            pc.DRY = False
            pc.check_summary = lambda _url: []
            pc.ledger = lambda **_kwargs: None

            vp = pc.ci_findings(759, 1, "a" * 40, [{"name": "ci/tests"}], main=MAIN)

            self.assertIn(f"main {MAIN}", vp.read_text().splitlines())


if __name__ == "__main__":
    unittest.main()
