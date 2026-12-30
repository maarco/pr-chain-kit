"""Issue branches only hold open issues while their PR or recent commit warrants it."""
import fixture_config  # noqa: I001

import contextlib
import importlib.machinery
import importlib.util
import io
import os
import pathlib
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = tempfile.TemporaryDirectory(prefix="issue453-")
os.environ.update(
    PR_CHAIN_CONFIG=str(fixture_config.path()),
    KIT_WORK=str(pathlib.Path(TMP.name) / "work"),
    PR_CHAIN_WT_ROOT=str(pathlib.Path(TMP.name) / "wt"),
)
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("prchain_issue453", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class IssueBranchPicker(unittest.TestCase):
    def test_same_named_merged_fork_pr_does_not_hold_stale_origin_branch(self):
        issue = {"number": 457, "title": "stale origin branch", "labels": [{"name": "bug"}], "assignees": []}
        branch = "fix/issue-457-fork-collision"
        sha = "f" * 40
        pull_requests = [{
            "number": 903,
            "headRefName": branch,
            "state": "MERGED",
            "mergedAt": "2026-12-01T00:00:00Z",
            "isCrossRepository": True,
        }]
        now = time.time()
        commit_reads = []

        class FakeGitHub:
            def prs(self, state="open", **_kwargs):
                return pull_requests if state == "all" else []

        def sh(*args, **_kwargs):
            output = f"{sha}\trefs/heads/{branch}\n" if "ls-remote" in args else ""
            return SimpleNamespace(stdout=output, returncode=0)

        def commit_read(key, _ttl, *_args):
            commit_reads.append(key)
            committed = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 4 * 86400))
            return {"commit": {"committer": {"date": committed}}}

        output = io.StringIO()
        with (
            patch.object(pc, "open_issues", return_value=[issue]),
            patch.object(pc, "list_prs", return_value=[]),
            patch.object(pc, "gh_client", return_value=FakeGitHub()),
            patch.object(pc, "gh_cached", side_effect=commit_read),
            patch.object(pc, "local_issue_work", return_value=None),
            patch.object(pc, "build_history", return_value={}),
            patch.object(pc, "sh", side_effect=sh),
            contextlib.redirect_stdout(output),
        ):
            picked = pc.pick_issue()

        self.assertEqual(picked, 457)
        self.assertEqual(len(commit_reads), 1)
        self.assertIn(f"{branch}: no PR", output.getvalue())

    def test_stale_orphan_is_reclaimed_and_pr_states_are_distinguished(self):
        issues = [
            {"number": number, "title": title, "labels": [{"name": "bug"}], "assignees": []}
            for number, title in (
                (452, "merged branch"),
                (453, "stale branch without a PR"),
                (454, "closed PR branch"),
                (455, "recent branch without a PR"),
                (456, "open PR branch"),
            )
        ]
        heads = {
            "a" * 40: "fix/issue-452-merged",
            "b" * 40: "fix/issue-453-stale",
            "c" * 40: "fix/issue-454-closed",
            "d" * 40: "fix/issue-455-recent",
            "e" * 40: "fix/issue-456-open",
        }
        pull_requests = [
            {"number": 900, "headRefName": "fix/issue-452-merged", "state": "MERGED", "mergedAt": "2026-12-01T00:00:00Z"},
            {"number": 901, "headRefName": "fix/issue-454-closed", "state": "CLOSED", "mergedAt": None},
            {"number": 902, "headRefName": "fix/issue-456-open", "state": "OPEN", "mergedAt": None},
        ]
        now = time.time()
        commit_times = {
            "b" * 40: now - 4 * 86400,
            "d" * 40: now - 86400,
        }

        class FakeGitHub:
            def prs(self, state="open", **_kwargs):
                return pull_requests if state == "all" else []

        def sh(*args, **_kwargs):
            if "ls-remote" in args:
                output = "".join(f"{sha}\trefs/heads/{branch}\n" for sha, branch in heads.items())
            else:
                output = ""
            return SimpleNamespace(stdout=output, returncode=0)

        def commit_read(key, _ttl, *args):
            sha = next(sha for sha in commit_times if sha in " ".join(args) or sha in key)
            committed = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(commit_times[sha]))
            return {"commit": {"committer": {"date": committed}}}

        output = io.StringIO()
        with (
            patch.object(pc, "open_issues", return_value=issues),
            patch.object(pc, "list_prs", return_value=[]),
            patch.object(pc, "gh_client", return_value=FakeGitHub()),
            patch.object(pc, "gh_cached", side_effect=commit_read),
            patch.object(pc, "local_issue_work", return_value=None),
            patch.object(pc, "build_history", return_value={}),
            patch.object(pc, "sh", side_effect=sh),
            contextlib.redirect_stdout(output),
        ):
            picked = pc.pick_issue()

        self.assertEqual(picked, 453)
        lines = output.getvalue()
        self.assertIn("fix/issue-452-merged", lines)
        self.assertIn("MERGED PR #900", lines)
        self.assertIn("fix/issue-454-closed", lines)
        self.assertIn("CLOSED", lines)
        self.assertRegex(lines, r"issue\s+454\s+closed PR branch\s+.*FREE")
        self.assertIn("fix/issue-455-recent", lines)
        self.assertIn("no PR", lines)
        self.assertIn("fix/issue-456-open", lines)
        self.assertIn("OPEN PR #902", lines)

    def test_internal_pr_chain_refs_are_not_issue_branches(self):
        output = "\n".join((
            f"{'a' * 40}\trefs/heads/pr-chain-state/issue-34",
            f"{'b' * 40}\trefs/heads/pr-chain-staging/issue-35/run-1",
            f"{'c' * 40}\trefs/heads/fix/issue-36-stale",
        ))

        branches = pc.issue_branches.remote_issue_branches(output)

        self.assertEqual([branch["branch"] for branch in branches], ["fix/issue-36-stale"])

    def test_issue_number_may_be_followed_by_an_underscore_but_not_a_letter_or_digit(self):
        output = "\n".join((
            f"{'a' * 40}\trefs/heads/fix/issue-34_owner",
            f"{'b' * 40}\trefs/heads/fix/issue-35",
            f"{'c' * 40}\trefs/heads/fix/issue-36b",
        ))

        branches = pc.issue_branches.remote_issue_branches(output)

        self.assertEqual([(branch["number"], branch["branch"]) for branch in branches],
                         [(34, "fix/issue-34_owner"), (35, "fix/issue-35")])

    def test_unicode_word_boundaries_do_not_hold_an_unrelated_issue(self):
        issue = {"number": 36, "title": "unicode boundary", "labels": [{"name": "bug"}], "assignees": []}
        sha = "a" * 40
        now = time.time()

        class FakeGitHub:
            def prs(self, state="open", **_kwargs):
                return []

        for branch in (
            "fix/issue-36échec",
            "fixéissue-36",
            "fix/issue-36\u0301chec",
            "fixe\u0301issue-36",
            "fix/issue-36\u203ffeature",
        ):
            with self.subTest(branch=branch):
                def sh(*args, _branch=branch, **_kwargs):
                    output = f"{sha}\trefs/heads/{_branch}\n" if "ls-remote" in args else ""
                    return SimpleNamespace(stdout=output, returncode=0)

                def commit_read(*_args):
                    committed = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 86400))
                    return {"commit": {"committer": {"date": committed}}}

                with (
                    patch.object(pc, "open_issues", return_value=[issue]),
                    patch.object(pc, "list_prs", return_value=[]),
                    patch.object(pc, "gh_client", return_value=FakeGitHub()),
                    patch.object(pc, "gh_cached", side_effect=commit_read),
                    patch.object(pc, "local_issue_work", return_value=None),
                    patch.object(pc, "build_history", return_value={}),
                    patch.object(pc, "sh", side_effect=sh),
                ):
                    picked = pc.pick_issue()

                self.assertEqual(picked, 36)

    def test_unclassified_issue_like_ref_does_not_hold_issue(self):
        issue = {"number": 36, "title": "stale", "labels": [{"name": "bug"}], "assignees": []}
        branch = "fix/issue-36b-stale"

        def sh(*args, **_kwargs):
            output = f"{'a' * 40}\trefs/heads/{branch}\n" if "ls-remote" in args else ""
            return SimpleNamespace(stdout=output, returncode=0)

        with (
            patch.object(pc, "open_issues", return_value=[issue]),
            patch.object(pc, "list_prs", return_value=[]),
            patch.object(pc, "local_issue_work", return_value=None),
            patch.object(pc, "build_history", return_value={}),
            patch.object(pc, "sh", side_effect=sh),
        ):
            picked = pc.pick_issue()

        self.assertEqual(picked, 36)


if __name__ == "__main__":
    unittest.main()
