"""A stacked pull request leaves its parking when the pull request that owns its base branch merged (#764)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import unittest
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
shared_config = import_module("shared_config")
shared_publisher = import_module("shared_publisher")
shared_steps = import_module("shared_steps")

REPO = "fixture/example"
OWNERS = {
    "feature-merged": [{"number": 7, "state": "MERGED", "baseRefName": "main", "headRefOid": "a" * 40}],
    "feature-open": [{"number": 6, "state": "OPEN", "baseRefName": "main"}],
    "feature-closed": [{"number": 5, "state": "CLOSED", "baseRefName": "main"}],
    "feature-elsewhere": [{"number": 4, "state": "MERGED", "baseRefName": "feature-open"}],
    "feature-reused": [{"number": 3, "state": "MERGED", "baseRefName": "main", "headRefOid": "a" * 40},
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
        self.base_branch_prs_impl = getattr(pc, "base_branch_prs", None)
        for name, value in (("exclusion", lambda *a: None), ("batch_pr_reason", lambda *a: None),
                            ("base_branch_prs", lambda branch, fresh=False: OWNERS.get(branch, [])),
                            ("gh_json", lambda *_args: {"commit": {"sha": "a" * 40}}),
                            ("sh", Mock(return_value=SimpleNamespace(returncode=0, stdout="", stderr=""))),
                            ("log", Mock())):
            patcher = patch.object(pc, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.ctx = SimpleNamespace(pc=pc, shared=SimpleNamespace(authority=SimpleNamespace(read=lambda r: None)),
                                   external_entry="auto", external_context={}, why=None)

    def candidate(self, base, **extra):
        return shared_steps._pr_is_candidate(self.ctx, row(8, base, **extra))

    def test_owner_cache_key_distinguishes_branch_punctuation(self):
        self.assertTrue(callable(self.base_branch_prs_impl), "stacked base owner lookup is missing")

        def owners(*args):
            branch = args[args.index("--head") + 1]
            number = 1 if branch.endswith("feature/a") else 2
            return [{"number": number, "state": "OPEN", "baseRefName": "main", "isCrossRepository": False}]

        with (
            tempfile.TemporaryDirectory() as scratch,
            patch.object(self.pc, "GH_CACHE", Path(scratch)),
            patch.object(self.pc, "DRY", False),
            patch.object(self.pc, "base_branch_prs", self.base_branch_prs_impl),
            patch.object(self.pc, "gh_json", side_effect=owners),
        ):
            self.assertEqual(self.pc.base_branch_prs("feature/a")[0]["number"], 1)
            self.assertEqual(self.pc.base_branch_prs("feature_a")[0]["number"], 2)

    def test_an_open_fork_pr_with_the_same_head_does_not_own_the_base(self):
        self.assertTrue(callable(self.base_branch_prs_impl), "stacked base owner lookup is missing")
        rows = [
            {"number": 7, "state": "MERGED", "baseRefName": "main", "headRefOid": "a" * 40,
             "isCrossRepository": False},
            {"number": 99, "state": "OPEN", "baseRefName": "main", "isCrossRepository": True},
        ]

        def owners(*args):
            if len(args) > 1 and "/branches/" in args[1]:
                return {"commit": {"sha": "a" * 40}}
            fields = args[args.index("--json") + 1].split(",")
            return [{key: value for key, value in owner.items() if key in fields} for owner in rows]

        with (
            tempfile.TemporaryDirectory() as scratch,
            patch.object(self.pc, "GH_CACHE", Path(scratch)),
            patch.object(self.pc, "DRY", False),
            patch.object(self.pc, "base_branch_prs", self.base_branch_prs_impl),
            patch.object(self.pc, "gh_json", side_effect=owners),
        ):
            reason, merged_owner = shared_steps._stacked_state(self.ctx, row(8, "feature-merged"))

        self.assertIsNone(reason)
        self.assertEqual(merged_owner, 7)

    def test_retarget_rechecks_owner_after_branch_reuse(self):
        self.assertTrue(callable(self.base_branch_prs_impl), "stacked base owner lookup is missing")
        current = [
            [{"number": 7, "state": "MERGED", "baseRefName": "main", "isCrossRepository": False}],
            [{"number": 9, "state": "OPEN", "baseRefName": "main", "isCrossRepository": False}],
        ]

        with (
            tempfile.TemporaryDirectory() as scratch,
            patch.object(self.pc, "GH_CACHE", Path(scratch)),
            patch.object(self.pc, "DRY", False),
            patch.object(self.pc, "base_branch_prs", self.base_branch_prs_impl),
            patch.object(self.pc, "gh_json", side_effect=current) as query,
        ):
            self.assertEqual(self.pc.base_branch_prs("feature-reused")[0]["number"], 7)
            moved = shared_steps._retarget_stacked(self.ctx, 8, row(8, "feature-reused"))

        self.assertFalse(moved, "a fresh open owner must keep the dependent parked")
        self.assertEqual(query.call_count, 2)
        self.pc.sh.assert_not_called()

    def test_closed_branch_reuse_does_not_use_an_older_merged_owner(self):
        self.assertTrue(callable(self.base_branch_prs_impl), "stacked base owner lookup is missing")
        owners = [
            {"number": 7, "state": "MERGED", "baseRefName": "main", "headRefOid": "a" * 40,
             "isCrossRepository": False},
            {"number": 9, "state": "CLOSED", "baseRefName": "main", "isCrossRepository": False},
        ]

        with (
            patch.object(self.pc, "base_branch_prs", return_value=owners),
            patch.object(
                self.pc,
                "move_pr_base",
                return_value=SimpleNamespace(returncode=0, stdout="", stderr=""),
            ) as move,
        ):
            moved = shared_steps._retarget_stacked(self.ctx, 8, row(8, "feature-reused"))

        self.assertFalse(moved, "a closed unmerged reuse must not authorize the older merge")
        move.assert_not_called()

    def test_newer_merged_owner_supersedes_an_older_closed_pr(self):
        self.assertTrue(callable(self.base_branch_prs_impl), "stacked base owner lookup is missing")
        owners = [
            {"number": 7, "state": "MERGED", "baseRefName": "main", "headRefOid": "a" * 40,
             "isCrossRepository": False},
            {"number": 5, "state": "CLOSED", "baseRefName": "main", "isCrossRepository": False},
        ]

        with (
            patch.object(self.pc, "base_branch_prs", return_value=owners),
            patch.object(
                self.pc,
                "move_pr_base",
                return_value=SimpleNamespace(returncode=0, stdout="", stderr=""),
            ) as move,
        ):
            moved = shared_steps._retarget_stacked(self.ctx, 8, row(8, "feature-reused"))

        self.assertTrue(moved)
        move.assert_called_once_with(8)

    def test_owner_lookup_fails_closed_when_cli_limit_is_reached(self):
        self.assertTrue(callable(self.base_branch_prs_impl), "stacked base owner lookup is missing")
        owners = [{"number": 7, "state": "MERGED", "baseRefName": "main", "headRefOid": "a" * 40,
                   "isCrossRepository": False}]
        owners.extend(
            {"number": number, "state": "CLOSED", "baseRefName": "main", "isCrossRepository": False}
            for number in range(100, 1099)
        )
        owners.append({"number": 9, "state": "OPEN", "baseRefName": "main", "isCrossRepository": False})

        def limited(*args):
            return owners[:1000 if "--limit" in args else 30]

        with (
            tempfile.TemporaryDirectory() as scratch,
            patch.object(self.pc, "GH_CACHE", Path(scratch)),
            patch.object(self.pc, "DRY", False),
            patch.object(self.pc, "base_branch_prs", self.base_branch_prs_impl),
            patch.object(self.pc, "gh_json", side_effect=limited),
            patch.object(
                self.pc,
                "move_pr_base",
                return_value=SimpleNamespace(returncode=0, stdout="", stderr=""),
            ) as move,
        ):
            moved = shared_steps._retarget_stacked(self.ctx, 8, row(8, "feature-reused"))

        self.assertFalse(moved, "a truncated owner list cannot prove that the base owner merged")
        move.assert_not_called()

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
        reason = getattr(shared_steps, "_stacked_reason", None)
        self.assertTrue(callable(reason), "stacked base parking reason is missing")
        self.assertIsNone(reason(self.ctx, row(8, "main")))
        self.assertIsNone(reason(self.ctx, row(8, "feature-merged")))
        self.assertIn("#6", reason(self.ctx, row(8, "feature-open")))
        self.assertIn("a person", reason(self.ctx, row(8, "feature-closed")))
        self.assertIn("#5", reason(self.ctx, row(8, "feature-closed")))
        self.assertIn("a person", reason(self.ctx, row(8, "feature-nobody")))

    def test_the_claimed_run_moves_the_base_and_says_so(self):
        retarget = getattr(shared_steps, "_retarget_stacked", None)
        self.assertTrue(callable(retarget), "stacked base retargeting is missing")
        self.assertTrue(retarget(self.ctx, 8, row(8, "feature-merged")))
        self.pc.sh.assert_called_once_with("gh", "pr", "edit", "8", "-R", self.pc.REPO, "--base", "main")
        self.assertIn("#7", self.pc.log.call_args.args[0])

    def test_batch_landed_base_wakes_its_stacked_dependent(self):
        head = "b" * 40
        saved = {"status": "BATCH-READY", "head": head, "gate_head": head}
        owner = {"number": 7, "state": "MERGED", "baseRefName": "main", "headRefOid": "a" * 40}
        dependent = row(8, "feature-batched", state="OPEN")
        planned, started = [], []

        def plan(_batch, live, ready, skip, stacked, _rows, _chains):
            planned.append((live, ready, set(skip), set(stacked)))

        with (
            tempfile.TemporaryDirectory() as scratch,
            patch.object(self.pc, "BATCH", Path(scratch) / "batch.json"),
            patch.object(self.pc, "STOPFILE", Path(scratch) / "STOP"),
            patch.object(self.pc, "SHARED_BATCH_VERIFIED", None),
            patch.object(self.pc, "batch_ready", return_value={8: saved}),
            patch.object(self.pc, "pr_info", return_value=dependent),
            patch.object(self.pc, "branch_head", return_value=head),
            patch.object(self.pc, "base_branch_prs", return_value=[owner]),
            patch.object(self.pc, "batch_plan", side_effect=plan),
            patch.object(self.pc, "_shared_batch_finish_claims"),
            patch.object(self.pc, "drop_shared_owner"),
            patch.object(
                self.pc,
                "run_chain",
                side_effect=lambda number, _args, **kwargs: started.append((number, kwargs)) or "CHAINED",
            ),
        ):
            self.pc._batch_step_body(SimpleNamespace())

        self.assertEqual(len(planned), 1)
        self.assertIn(8, planned[0][2], "the resumed dependent must stay out of a new batch")
        self.assertEqual([number for number, _kwargs in started], [8])
        self.assertEqual(started[0][1]["entry"], "resume")
        self.assertEqual(started[0][1]["context"], {"resume_candidates": [(8, saved)]})

    def test_member_of_landed_batch_wakes_its_stacked_dependent(self):
        owner_head, dependent_head = "c" * 40, "d" * 40
        owner_saved = {"status": "BATCH-READY", "head": owner_head, "gate_head": owner_head}
        dependent_saved = {"status": "BATCH-READY", "head": dependent_head, "gate_head": dependent_head}
        owner = row(7, "main", state="MERGED", headRefOid=owner_head)
        dependent = row(8, "feature-batched", headRefOid=dependent_head)
        started = []

        with (
            tempfile.TemporaryDirectory() as scratch,
            patch.object(self.pc, "BATCH", Path(scratch) / "batch.json"),
            patch.object(self.pc, "STOPFILE", Path(scratch) / "STOP"),
            patch.object(self.pc, "SHARED_BATCH_VERIFIED", None),
            patch.object(self.pc, "batch_ready", return_value={7: owner_saved, 8: dependent_saved}),
            patch.object(self.pc, "pr_info", side_effect=lambda number: owner if number == 7 else dependent),
            patch.object(self.pc, "branch_head", side_effect=lambda info: info["headRefOid"]),
            patch.object(
                self.pc,
                "base_branch_prs",
                return_value=[{"number": 7, "state": "MERGED", "baseRefName": "main", "headRefOid": owner_head}],
            ),
            patch.object(self.pc, "pr_state", return_value="MERGED"),
            patch.object(
                self.pc,
                "gh_json",
                side_effect=lambda *args: {"commit": {"sha": owner_head}} if "/branches/" in args[1]
                else {"state": "MERGED"},
            ),
            patch.object(self.pc, "batch_landed") as batch_landed,
            patch.object(self.pc, "_shared_batch_finish_claims"),
            patch.object(self.pc, "drop_shared_owner"),
            patch.object(
                self.pc,
                "run_chain",
                side_effect=lambda number, _args, **kwargs: started.append((number, kwargs)) or "CHAINED",
            ),
        ):
            batch = {
                "pr": 9,
                "heads": {"7": owner_head},
                "branch": "merge-flow/fixture",
                "base": "e" * 40,
                "commit": "f" * 40,
                "queue": [],
                "held": [],
            }
            self.pc.batch_save(batch)
            self.pc._batch_step_body(SimpleNamespace())

        batch_landed.assert_called_once()
        self.assertEqual(batch_landed.call_args.args[0]["heads"], {"7": owner_head})
        self.assertEqual([number for number, _kwargs in started], [8])
        self.assertEqual(started[0][1]["entry"], "resume")

    def test_a_waiting_base_is_not_moved(self):
        retarget = getattr(shared_steps, "_retarget_stacked", None)
        self.assertTrue(callable(retarget), "stacked base retargeting is missing")
        for base in ("feature-open", "feature-closed", "feature-nobody"):
            self.assertFalse(retarget(self.ctx, 8, row(8, base)), base)
        self.pc.sh.assert_not_called()

    def test_a_base_advanced_after_its_owner_merged_stays_parked(self):
        retarget = getattr(shared_steps, "_retarget_stacked", None)
        self.assertTrue(callable(retarget), "stacked base retargeting is missing")
        owner = {"number": 7, "state": "MERGED", "baseRefName": "main", "headRefOid": "a" * 40}
        with (
            patch.object(self.pc, "base_branch_prs", return_value=[owner]),
            patch.object(self.pc, "gh_json", return_value={"commit": {"sha": "b" * 40}}) as branch_read,
            patch.object(
                self.pc,
                "move_pr_base",
                return_value=SimpleNamespace(returncode=0, stdout="", stderr=""),
            ) as move,
        ):
            moved = retarget(self.ctx, 8, row(8, "feature"))

        self.assertFalse(moved, "the merged owner does not cover commits pushed to the base branch later")
        branch_read.assert_called_once_with("api", f"repos/{REPO}/branches/feature")
        move.assert_not_called()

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
