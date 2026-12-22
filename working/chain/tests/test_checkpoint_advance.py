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
    def test_final_capture_logs_a_diverged_checkpoint_when_workflow_is_pinned(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "chain"
            remote = root / "remote.git"
            pusher = root / "pusher"
            repo.mkdir()
            env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "test",
                "GIT_AUTHOR_EMAIL": "test@example.invalid",
                "GIT_COMMITTER_NAME": "test",
                "GIT_COMMITTER_EMAIL": "test@example.invalid",
            }

            def git(path, *args):
                return subprocess.check_output(
                    ["git", "-C", str(path), *args], env=env, text=True
                ).strip()

            subprocess.check_call(["git", "init", "--bare", "-q", str(remote)])
            git(repo, "init", "-q")
            git(repo, "config", "user.name", "test")
            git(repo, "config", "user.email", "test@example.invalid")
            (repo / "shared.txt").write_text("A")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "A")
            git(repo, "checkout", "-q", "-b", "pr")
            git(repo, "remote", "add", "origin", str(remote))
            git(repo, "push", "-q", "-u", "origin", "pr")

            fixer_commits = []
            for index in range(6):
                (repo / f"fixer-{index}.txt").write_text(f"F{index}")
                git(repo, "add", ".")
                git(repo, "commit", "-qm", f"fixer commit F{index}")
                fixer_commits.append(git(repo, "rev-parse", "HEAD"))
            fixer_commit = fixer_commits[-1]
            fixer_tree = git(repo, "rev-parse", "HEAD^{tree}")

            subprocess.check_call(
                ["git", "clone", "-q", "--branch", "pr", str(remote), str(pusher)]
            )
            git(pusher, "config", "user.name", "test")
            git(pusher, "config", "user.email", "test@example.invalid")
            (pusher / "branch.txt").write_text("B")
            git(pusher, "add", ".")
            git(pusher, "commit", "-qm", "branch commit B")
            git(pusher, "push", "-q", "origin", "pr")
            head = git(pusher, "rev-parse", "HEAD")

            manifest = {
                "base_oid": fixer_commit,
                "staged_tree_oid": fixer_tree,
                "working_tree_oid": fixer_tree,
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
            logs = []
            owner = SimpleNamespace(
                supervisor=None, authority=authority, resource="pr:1"
            )
            ctx = SimpleNamespace(
                pc=SimpleNamespace(
                    fetch=lambda _info: git(repo, "fetch", "-q", "origin", "pr"),
                    log=logs.append,
                ),
                info=None,
            )

            def publish(_ctx, _owner, worktree, *, pinned_head):
                self.assertEqual(pinned_head, head)
                self.assertEqual((worktree / "branch.txt").read_text(), "B")
                for index in range(6):
                    self.assertFalse((worktree / f"fixer-{index}.txt").exists())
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
            for commit in fixer_commits:
                self.assertIn(commit, " ".join(logs))

            with patch.object(
                shared_steps, "_verify_final_pr_head", return_value=({}, head)
            ), patch.object(
                shared_steps,
                "_checkpoint_workflow_state",
                return_value={"head": fixer_commit},
            ), patch.object(
                shared_steps, "_read_remote_checkpoint", return_value=previous
            ), patch.object(
                shared_steps,
                "_publish_checkpoint_from_worktree",
                side_effect=AssertionError("an unpinned workflow must not publish"),
            ):
                rejected = shared_steps._final_parked_checkpoint(ctx, owner)

            self.assertEqual(rejected.status, "rejected")
            self.assertIn("not pinned", rejected.detail)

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
            logs = []
            ctx = SimpleNamespace(pc=SimpleNamespace(log=logs.append), info=None)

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
            def publish_unrelated(_ctx, _owner, worktree, *, pinned_head):
                self.assertEqual(pinned_head, unrelated_head)
                self.assertEqual((worktree / "file").read_text(), "unrelated root")
                self.assertFalse((worktree / "probe.txt").exists())
                self.assertIn(base, " ".join(logs))
                return SimpleNamespace(status="confirmed")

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
                side_effect=publish_unrelated,
            ):
                accepted = shared_steps._final_parked_checkpoint(ctx, owner)

            self.assertEqual(accepted.status, "confirmed")


if __name__ == "__main__":
    unittest.main()
