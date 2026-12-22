"""Regression coverage for fake secrets already present on the default branch."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_checkpoint
from shared_worker import isolated_command


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


class ConflictFixerFakeSecretTest(unittest.TestCase):
    def test_default_branch_fake_secret_is_inherited_during_conflicted_merge(self):
        with tempfile.TemporaryDirectory(prefix="issue-596-merge-") as temporary:
            repo = Path(temporary) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
            git(repo, "config", "user.name", "test")
            git(repo, "config", "user.email", "test@example.invalid")
            (repo / "conflict.txt").write_text("base\n", encoding="utf-8")
            git(repo, "add", "conflict.txt")
            git(repo, "commit", "-m", "base")

            git(repo, "checkout", "-b", "pr")
            (repo / "conflict.txt").write_text("pull request\n", encoding="utf-8")
            git(repo, "add", "conflict.txt")
            git(repo, "commit", "-m", "pull request change")
            pr_head = git(repo, "rev-parse", "HEAD")

            git(repo, "checkout", "main")
            (repo / "conflict.txt").write_text("default branch\n", encoding="utf-8")
            fixture = repo / "chain" / "tests" / "test_issue_82_container_egress.py"
            fixture.parent.mkdir(parents=True)
            fixture.write_text(
                'FAKE_KEY = "github_pat_' + "x" * 45 + '"\n', encoding="utf-8"
            )
            git(repo, "add", "conflict.txt", str(fixture.relative_to(repo)))
            git(repo, "commit", "-m", "default branch fixture")
            default_head = git(repo, "rev-parse", "HEAD")
            git(repo, "checkout", "pr")

            worker = isolated_command(
                ["/usr/bin/true"], repo, workspace_writable=True, backend="host"
            )
            try:
                worker.prepare_conflicted_merge(default_head)
                self.assertEqual(worker.workspace_merge_head, default_head)
                self.assertIn("UU conflict.txt", git(worker.workspace_root, "status", "--short"))

                (worker.workspace_root / "conflict.txt").write_text(
                    "resolved conflict\n", encoding="utf-8"
                )
                git(worker.workspace_root, "add", "conflict.txt")
                git(worker.workspace_root, "commit", "-m", "resolve default branch conflict")
                merged_tree = git(worker.workspace_root, "rev-parse", "HEAD^{tree}")
                inventory = shared_checkpoint._tree_inventory(
                    worker.workspace_root,
                    pr_head,
                    (merged_tree,),
                    exclusions=shared_checkpoint.DEFAULT_EXCLUSIONS,
                    max_file_bytes=8 * 1024 * 1024,
                    max_total_bytes=64 * 1024 * 1024,
                    inherited_oid=default_head,
                )
                self.assertGreater(inventory[0], 0)

                checkpoint_args = {
                    "repository": "example/project",
                    "resource": {
                        "repository": "example/project",
                        "kind": "pr",
                        "number": 596,
                    },
                    "generation": "generation-1",
                    "run_id": "run-1",
                    "stage": "BUILD",
                    "config_version": "issue-596-test",
                }
                checkpoint = shared_checkpoint.capture_checkpoint(
                    worker.workspace_root, **checkpoint_args
                )
                validation_args = {
                    key: checkpoint_args[key]
                    for key in ("repository", "resource", "generation", "run_id", "config_version")
                }
                verified = shared_checkpoint.validate_checkpoint(
                    worker.workspace_root,
                    checkpoint.commit_oid,
                    **validation_args,
                )
                self.assertEqual(checkpoint.digest, verified.digest)

                (worker.workspace_root / "untrusted-secret.txt").write_text(
                    "github_pat_" + "yZ2" * 15 + "\n", encoding="utf-8"
                )
                git(worker.workspace_root, "add", "untrusted-secret.txt")
                untrusted_tree = git(worker.workspace_root, "write-tree")
                with self.assertRaisesRegex(
                    shared_checkpoint.CheckpointPolicyError, "secret-like"
                ):
                    shared_checkpoint._tree_inventory(
                        worker.workspace_root,
                        pr_head,
                        (untrusted_tree,),
                        exclusions=shared_checkpoint.DEFAULT_EXCLUSIONS,
                        max_file_bytes=8 * 1024 * 1024,
                        max_total_bytes=64 * 1024 * 1024,
                        inherited_oid=default_head,
                    )
                with self.assertRaisesRegex(
                    shared_checkpoint.CheckpointPolicyError, "secret-like"
                ):
                    shared_checkpoint.capture_checkpoint(
                        worker.workspace_root, **checkpoint_args
                    )
            finally:
                worker.close()


if __name__ == "__main__":
    unittest.main()
