"""Batch membership survives a missing or unreadable local manifest."""
import fixture_config  # noqa: E402,I001

import importlib.machinery
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]


class BatchMemberFallbackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scratch = tempfile.TemporaryDirectory(prefix="batch-member-")
        cls.root = Path(cls.scratch.name)
        os.environ.update(
            PR_CHAIN_CONFIG=fixture_config.path(),
            KIT_WORK=str(cls.root / "work"),
            PR_CHAIN_WT_ROOT=str(cls.root / "worktrees"),
        )
        sys.path.insert(0, str(ROOT / "chain"))
        loader = importlib.machinery.SourceFileLoader(
            "prchain_batch_member_test", str(ROOT / "bin/pr-chain")
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        cls.pc = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.pc)

    @classmethod
    def tearDownClass(cls):
        cls.scratch.cleanup()

    def setUp(self):
        self.pc.BATCH = self.root / "missing-batch.json"
        self.pc.BATCH.unlink(missing_ok=True)
        self.pc._shared_batch_authority = Mock(return_value=object())

    def test_missing_manifest_rediscovers_an_open_group_member(self):
        with patch.object(self.pc.CFG, "land_mode", "batch"):
            self.pc._shared_batch_discover_open = Mock(
                return_value={"pr": 900, "heads": {"42": "a" * 40}}
            )

            self.assertEqual(
                self.pc.batch_member_reason(42), "open merge-flow batch member"
            )
            self.pc._shared_batch_discover_open.assert_called_once()

    def test_unreadable_manifest_fails_closed_when_discovery_fails(self):
        self.pc.BATCH.write_text("not json", encoding="utf-8")
        with patch.object(self.pc.CFG, "land_mode", "batch"):
            self.pc._shared_batch_discover_open = Mock(
                side_effect=RuntimeError("GitHub unavailable")
            )

            self.assertTrue(self.pc.batch_member_reason(42))

    def test_other_land_modes_do_not_need_batch_membership(self):
        with patch.object(self.pc.CFG, "land_mode", "single"):
            self.pc._shared_batch_discover_open = Mock(
                side_effect=RuntimeError("GitHub unavailable")
            )

            self.assertIsNone(self.pc.batch_member_reason(42))
            self.pc._shared_batch_discover_open.assert_not_called()


if __name__ == "__main__":
    raise SystemExit(unittest.main())
