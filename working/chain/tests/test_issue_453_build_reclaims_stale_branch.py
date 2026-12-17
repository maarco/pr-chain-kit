"""A stale branch can be left alone while a fresh issue build gets its own branch."""
import importlib.machinery
import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = tempfile.TemporaryDirectory(prefix="issue453-build-")
os.environ.update(
    PR_CHAIN_CONFIG=str(ROOT / "chain/tests/test-config.toml"),
    KIT_WORK=str(pathlib.Path(TMP.name) / "work"),
    PR_CHAIN_WT_ROOT=str(pathlib.Path(TMP.name) / "wt"),
)
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("prchain_issue453_build", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class ReachedWorktree(Exception):
    pass


class ReclaimStaleBranch(unittest.TestCase):
    def test_old_branch_is_preserved_and_build_uses_a_fresh_branch(self):
        issue = {"number": 453, "title": "Example", "body": "", "state": "OPEN"}
        old_branch = "fix/issue-453-example"
        base = "a" * 40
        worktree_branches = []

        def gh_json(*args):
            if args[:2] == ("pr", "list"):
                return []
            if args[:2] == ("issue", "view"):
                return issue
            raise AssertionError(f"unexpected GitHub read: {args}")

        def sh(*args, **_kwargs):
            if "ls-remote" in args:
                branch = args[-1] if args[-1] != "origin" else ""
                output = f"{'b' * 40}\trefs/heads/{old_branch}\n" if branch == old_branch else ""
                return subprocess.CompletedProcess(args, 0, output, "")
            if "rev-parse" in args:
                return subprocess.CompletedProcess(args, 0, base + "\n", "")
            if "show-ref" in args:
                return subprocess.CompletedProcess(args, 1, "", "")
            return subprocess.CompletedProcess(args, 0, "", "")

        def make_wt(_path, _ref, branch=None):
            worktree_branches.append(branch)
            raise ReachedWorktree

        pc.issue_branch_statuses = lambda _issues: {
            453: {
                "held": False,
                "reason": None,
                "branches": [{"branch": old_branch, "held": False, "reason": None}],
            }
        }
        with (
            patch.object(pc, "CHECKOUT", pathlib.Path(TMP.name) / "checkout"),
            patch.object(pc, "claim", return_value=True),
            patch.object(pc, "release"),
            patch.object(pc, "gh_json", side_effect=gh_json),
            patch.object(pc, "sh", side_effect=sh),
            patch.object(pc, "ledger"),
            patch.object(pc, "main_red_infra_reason", return_value=None),
            patch.object(pc, "issue_retry_allowed", return_value=False),
            patch.object(pc, "make_wt", side_effect=make_wt),
            patch.object(pc, "drop_wt"),
            patch.object(pc, "issue_end", side_effect=lambda _n, status, *_a, **_k: status),
            self.assertRaises(ReachedWorktree),
        ):
            pc.build_issue(453, SimpleNamespace(build_model="stub"))

        self.assertEqual(len(worktree_branches), 1)
        self.assertRegex(worktree_branches[0], r"^fix/issue-453-example-retry-[0-9a-f]{8}$")


if __name__ == "__main__":
    unittest.main()
