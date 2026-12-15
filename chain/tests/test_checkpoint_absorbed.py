"""A newer PR head may absorb a checkpoint without losing its saved edits."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps


class CheckpointAbsorbedTest(unittest.TestCase):
    def test_only_absorbed_changes_on_descendant_are_safe(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            env = {**os.environ, "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                   "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}

            def git(*args):
                return subprocess.check_output(["git", "-C", str(repo), *args], env=env, text=True).strip()

            git("init", "-q")
            (repo / "space name").write_text("old")
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            base_tree = git("rev-parse", "HEAD^{tree}")
            (repo / "space name").write_text("saved")
            git("add", ".")
            saved_tree = git("write-tree")
            git("commit", "-qm", "saved work")
            head = git("rev-parse", "HEAD")
            self.assertTrue(shared_steps._checkpoint_absorbed(repo, base, base_tree, saved_tree, head))
            self.assertTrue(shared_steps._checkpoint_absorbed(repo, base, saved_tree, saved_tree, head))
            (repo / "space name").write_text("other")
            git("add", ".")
            other_tree = git("write-tree")
            self.assertFalse(shared_steps._checkpoint_absorbed(repo, base, base_tree, other_tree, head))
            self.assertFalse(shared_steps._checkpoint_absorbed(repo, head, base_tree, saved_tree, base))
            self.assertFalse(shared_steps._checkpoint_absorbed(repo, base, base_tree, "bad-tree", head))

    def test_parking_uses_new_head_only_when_saved_work_is_present(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            env = {**os.environ, "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                   "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}

            def git(*args):
                return subprocess.check_output(["git", "-C", str(repo), *args], env=env, text=True).strip()

            git("init", "-q")
            (repo / "file").write_text("base")
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            base_tree = git("rev-parse", "HEAD^{tree}")
            (repo / "file").write_text("saved")
            git("add", ".")
            saved_tree = git("write-tree")
            git("commit", "-qm", "saved")
            head = git("rev-parse", "HEAD")
            (repo / "file").write_text("unmatched")
            git("add", ".")
            unmatched_tree = git("write-tree")
            git("reset", "--hard", "-q", "HEAD")
            manifest = {"base_oid": base, "staged_tree_oid": base_tree, "working_tree_oid": saved_tree}
            previous = SimpleNamespace(manifest=manifest)
            authority = SimpleNamespace(store=SimpleNamespace(repo_path=repo), read=lambda _resource: SimpleNamespace(
                record=SimpleNamespace(pending_effect=None)))
            owner = SimpleNamespace(supervisor=None, authority=authority, resource="pr:1")
            ctx = SimpleNamespace(pc=SimpleNamespace(), info=None)

            def publish(_ctx, _owner, worktree, *, pinned_head):
                self.assertEqual(pinned_head, head)
                self.assertEqual((worktree / "file").read_text(), "saved")
                return SimpleNamespace(status="confirmed")

            with patch.object(shared_steps, "_verify_final_pr_head", return_value=({}, head)), patch.object(
                shared_steps, "_checkpoint_workflow_state", return_value={"head": head}
            ), patch.object(shared_steps, "_read_remote_checkpoint", return_value=previous), patch.object(
                shared_steps, "_publish_checkpoint_from_worktree", side_effect=publish
            ):
                self.assertEqual(shared_steps._final_parked_checkpoint(ctx, owner).status, "confirmed")
                manifest["working_tree_oid"] = unmatched_tree
                result = shared_steps._final_parked_checkpoint(ctx, owner)
                self.assertEqual(result.status, "rejected")
                self.assertIn("dirty checkpoint", result.detail)


if __name__ == "__main__":
    unittest.main()
