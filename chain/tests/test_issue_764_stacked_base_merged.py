"""A stacked pull request leaves its parking when the pull request that owns its base branch merged (#764)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
import shared_config
import shared_publisher
import shared_steps

REPO = "fixture/example"
OWNERS = {
    "feature-merged": [{"number": 7, "state": "MERGED", "baseRefName": "main"}],
    "feature-open": [{"number": 6, "state": "OPEN", "baseRefName": "main"}],
    "feature-closed": [{"number": 5, "state": "CLOSED", "baseRefName": "main"}],
    "feature-elsewhere": [{"number": 4, "state": "MERGED", "baseRefName": "feature-open"}],
    "feature-reused": [{"number": 3, "state": "MERGED", "baseRefName": "main"},
                       {"number": 2, "state": "OPEN", "baseRefName": "main"}],
}


def row(number, base, **extra):
    return dict({"number": number, "baseRefName": base, "headRefName": f"b{number}", "headRefOid": "a" * 40,
                 "isCrossRepository": False, "author": {"login": "author"}, "state": "OPEN", "labels": []}, **extra)


class StackedBaseMerged(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.scratch.cleanup)
        home = Path(cls.scratch.name)
        env = patch.dict(os.environ, {"HOME": str(home), "PR_CHAIN_CONFIG": str(shared_config.create_manifest(
            home / "cfg", ROOT, {"repo": {"slug": REPO}, "accounts": {"authors": ["author"]},
                                 "paths": {"work": str(home / "work")}}))})
        env.start()
        cls.addClassCleanup(env.stop)
        loader = importlib.machinery.SourceFileLoader("pr_chain_issue_764", str(ROOT / "bin/pr-chain"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        cls.pc = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.pc)

    def setUp(self):
        pc = self.pc
        for name, value in (("exclusion", lambda *a: None), ("batch_pr_reason", lambda *a: None),
                            ("base_branch_prs", lambda branch: OWNERS.get(branch, [])),
                            ("sh", Mock(return_value=SimpleNamespace(returncode=0, stdout="", stderr=""))),
                            ("log", Mock())):
            patcher = patch.object(pc, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.ctx = SimpleNamespace(pc=pc, shared=SimpleNamespace(authority=SimpleNamespace(read=lambda r: None)),
                                   external_entry="auto", external_context={}, why=None)

    def candidate(self, base, **extra):
        return shared_steps._pr_is_candidate(self.ctx, row(8, base, **extra))

    def test_base_merged_into_main_is_taken_up(self):
        self.assertTrue(self.candidate("feature-merged"))

    def test_base_still_open_stays_parked(self):
        self.assertFalse(self.candidate("feature-open"))
        self.assertFalse(self.candidate("feature-reused"), "an open pull request on the branch outranks an older merge")

    def test_base_closed_without_merging_stays_parked(self):
        self.assertFalse(self.candidate("feature-closed"))
        self.assertFalse(self.candidate("feature-elsewhere"), "merged into another branch is not merged into main")
        self.assertFalse(self.candidate("feature-nobody"))

    def test_a_fork_is_never_taken_up(self):
        self.assertFalse(self.candidate("feature-merged", isCrossRepository=True))

    def test_the_reason_names_what_it_waits_for(self):
        reason = shared_steps._stacked_reason
        self.assertIsNone(reason(self.ctx, row(8, "main")))
        self.assertIsNone(reason(self.ctx, row(8, "feature-merged")))
        self.assertIn("#6", reason(self.ctx, row(8, "feature-open")))
        self.assertIn("a person", reason(self.ctx, row(8, "feature-closed")))
        self.assertIn("#5", reason(self.ctx, row(8, "feature-closed")))
        self.assertIn("a person", reason(self.ctx, row(8, "feature-nobody")))

    def test_the_claimed_run_moves_the_base_and_says_so(self):
        self.assertTrue(shared_steps._retarget_stacked(self.ctx, 8, row(8, "feature-merged")))
        self.pc.sh.assert_called_once_with("gh", "pr", "edit", "8", "-R", self.pc.REPO, "--base", "main")
        self.assertIn("#7", self.pc.log.call_args.args[0])

    def test_a_waiting_base_is_not_moved(self):
        for base in ("feature-open", "feature-closed", "feature-nobody"):
            self.assertFalse(shared_steps._retarget_stacked(self.ctx, 8, row(8, base)), base)
        self.pc.sh.assert_not_called()

    def test_the_publisher_can_confirm_a_base_change(self):
        argv = ["gh", "pr", "edit", "8", "-R", REPO, "--base", "main"]
        details = shared_publisher._state_details(argv, REPO)
        self.assertEqual(details, {"repository": REPO, "number": 8, "action": "base", "base": "main"})
        with patch("github.run", return_value=SimpleNamespace(stdout='{"base": {"ref": "main"}}')):
            self.assertIsNot(shared_publisher._observe_state(details), shared_publisher.Unknown)
        with patch("github.run", return_value=SimpleNamespace(stdout='{"base": {"ref": "feature-merged"}}')):
            self.assertIs(shared_publisher._observe_state(details), shared_publisher.Unknown)
        self.assertIsNone(shared_publisher._state_details([*argv, "--add-label", "x"], REPO), "one effect per command")


if __name__ == "__main__":
    unittest.main()
