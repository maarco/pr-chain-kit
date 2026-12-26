"""A file removed with `git rm` must not stop the save of an agent's other work (#895)."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared_checkpoint import capture_checkpoint, restore_checkpoint

RUN = {"repository": "example/project", "resource": {"repository": "example/project", "kind": "pr", "number": 7},
       "generation": "generation-1", "run_id": "run-1"}


def git(path: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout.strip()


class SaveAfterGitRmTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        git(self.repo, "config", "user.name", "test")
        git(self.repo, "config", "user.email", "test@example.invalid")
        for name in ("gone.txt", "keep.txt"):
            (self.repo / name).write_text(f"{name}\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")

    def saved_and_restored(self, **options) -> Path:
        saved = capture_checkpoint(self.repo, stage="fix", config_version="1", **RUN, **options)
        restored = self.root / "restored"
        restore_checkpoint(self.repo, saved.commit_oid, restored, **RUN)
        return restored

    def test_a_file_deleted_on_disk_only_stays_deleted(self):
        (self.repo / "gone.txt").unlink()
        restored = self.saved_and_restored()
        self.assertFalse((restored / "gone.txt").exists())
        self.assertEqual(git(restored, "status", "--porcelain"), "D gone.txt")  # git() strips the leading space

    def test_a_file_removed_with_git_rm_stays_removed(self):
        git(self.repo, "rm", "-q", "gone.txt")
        restored = self.saved_and_restored()
        self.assertFalse((restored / "gone.txt").exists())
        self.assertNotIn("gone.txt", git(restored, "ls-files"))

    def test_other_changes_are_saved_together_with_a_git_rm(self):
        git(self.repo, "rm", "-q", "gone.txt")
        (self.repo / "keep.txt").write_text("changed\n", encoding="utf-8")
        restored = self.saved_and_restored()
        self.assertFalse((restored / "gone.txt").exists())
        self.assertEqual((restored / "keep.txt").read_text(encoding="utf-8"), "changed\n")

    def test_a_file_written_again_after_git_rm_is_saved(self):
        git(self.repo, "rm", "-q", "gone.txt")
        (self.repo / "gone.txt").write_text("new text\n", encoding="utf-8")
        restored = self.saved_and_restored(allow_untracked=("gone.txt",))
        self.assertEqual((restored / "gone.txt").read_text(encoding="utf-8"), "new text\n")


if __name__ == "__main__":
    unittest.main()
