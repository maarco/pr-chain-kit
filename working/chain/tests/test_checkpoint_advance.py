"""Final parking advances past dirty checkpoints from a replaced PR head."""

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


class FinalParkCheckpointTest(unittest.TestCase):
    def test_final_capture_drops_dirty_work_when_head_advances(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "test",
                "GIT_AUTHOR_EMAIL": "test@example.invalid",
                "GIT_COMMITTER_NAME": "test",
                "GIT_COMMITTER_EMAIL": "test@example.invalid",
            }

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args], env=env, text=True
                ).strip()

            git("init", "-q")
            (repo / "file").write_text("base")
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            base_tree = git("rev-parse", "HEAD^{tree}")
            (repo / "probe.txt").write_text("review probe")
            git("add", "probe.txt")
            saved_tree = git("write-tree")
            git("reset", "--hard", "-q", base)
            (repo / "file").write_text("fixer result")
            git("add", "file")
            git("commit", "-qm", "fixer commit")
            head = git("rev-parse", "HEAD")

            manifest = {
                "base_oid": base,
                "staged_tree_oid": base_tree,
                "working_tree_oid": saved_tree,
            }
            previous = SimpleNamespace(
                manifest=manifest,
                claim_snapshot=SimpleNamespace(
                    record=SimpleNamespace(checkpoint_oid="old-checkpoint")
                ),
            )
            authority = SimpleNamespace(
                store=SimpleNamespace(repo_path=repo),
                read=lambda _resource: SimpleNamespace(
                    record=SimpleNamespace(pending_effect=None)
                ),
            )
            owner = SimpleNamespace(
                supervisor=None, authority=authority, resource="pr:1"
            )
            ctx = SimpleNamespace(pc=SimpleNamespace(), info=None)

            def publish(_ctx, _owner, worktree, *, pinned_head):
                self.assertEqual(pinned_head, head)
                self.assertEqual((worktree / "file").read_text(), "fixer result")
                self.assertFalse((worktree / "probe.txt").exists())
                return SimpleNamespace(status="confirmed")

            with patch.object(
                shared_steps, "_verify_final_pr_head", return_value=({}, head)
            ), patch.object(
                shared_steps, "_checkpoint_workflow_state", return_value={"head": head}
            ), patch.object(
                shared_steps, "_read_remote_checkpoint", return_value=previous
            ), patch.object(
                shared_steps, "_publish_checkpoint_from_worktree", side_effect=publish
            ):
                result = shared_steps._final_parked_checkpoint(ctx, owner)

            self.assertEqual(result.status, "confirmed")

            git("checkout", "--orphan", "unrelated")
            (repo / "file").write_text("unrelated root")
            git("add", ".")
            git("commit", "-qm", "unrelated root")
            unrelated_head = git("rev-parse", "HEAD")
            with patch.object(
                shared_steps, "_verify_final_pr_head", return_value=({}, unrelated_head)
            ), patch.object(
                shared_steps,
                "_checkpoint_workflow_state",
                return_value={"head": unrelated_head},
            ), patch.object(
                shared_steps, "_read_remote_checkpoint", return_value=previous
            ), patch.object(
                shared_steps,
                "_publish_checkpoint_from_worktree",
                side_effect=AssertionError("unrelated head must not be published"),
            ):
                rejected = shared_steps._final_parked_checkpoint(ctx, owner)

            self.assertEqual(rejected.status, "rejected")
            self.assertIn("cannot be advanced", rejected.detail)


if __name__ == "__main__":
    unittest.main()
