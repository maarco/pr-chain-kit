"""A stale issue branch can be left alone while a shared build gets a fresh branch."""
import fixture_config  # noqa: I001

import importlib.machinery
import importlib.util
import os
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = tempfile.TemporaryDirectory(prefix="issue453-build-")
os.environ.update(
    PR_CHAIN_CONFIG=str(fixture_config.path()),
    KIT_WORK=str(pathlib.Path(TMP.name) / "work"),
    PR_CHAIN_WT_ROOT=str(pathlib.Path(TMP.name) / "wt"),
)
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("prchain_issue453_build", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
shared_steps = importlib.import_module("shared_steps")


class ReclaimStaleBranch(unittest.TestCase):
    def test_old_branch_is_preserved_and_shared_claim_uses_a_fresh_branch(self):
        issue = {"number": 453, "title": "Example", "body": "", "state": "OPEN", "labels": []}
        old_branch = "fix/issue-453-example"
        status = {
            "held": False,
            "merged": False,
            "reason": None,
            "branches": [{"branch": old_branch, "state": "NO_PR", "held": False, "merged": False}],
        }
        pc.gh_json = lambda *_args: issue
        pc.issue_branch_statuses = lambda _issues: {453: status}
        ctx = SimpleNamespace(
            pc=pc,
            shared=SimpleNamespace(
                selected={"kind": "issue", "number": 453, "requested": True},
                workflow={"nodes": {"shared_pick_issue": {"settings": {"blocked_labels": []}}}},
            ),
            external_entry="issue",
        )
        with patch.object(shared_steps, "_route_candidate", return_value="ready"):
            result = shared_steps.shared_pick_issue(ctx, {})

        self.assertEqual(result, "picked")
        self.assertRegex(ctx.shared.selected["branch"], r"^fix/issue-453-example-retry-[0-9a-f]{8}$")


if __name__ == "__main__":
    unittest.main()
