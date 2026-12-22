"""A restored checkpoint can be captured again: the capture itself must not write the live index (#654)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_checkpoint
from shared_checkpoint import ConcurrentWorktreeChange, capture_checkpoint, restore_checkpoint

RUN = {"repository": "example/project", "resource": {"repository": "example/project", "kind": "pr", "number": 7},
       "generation": "generation-1", "run_id": "run-1"}


def git(path: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout.strip()


class CheckpointIndexRefreshTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        git(self.repo, "config", "user.name", "test")
        git(self.repo, "config", "user.email", "test@example.invalid")
        for name in ("package.json", "one.txt", "two.txt"):
            (self.repo / name).write_text(f"{name}\n", encoding="utf-8")
        (self.repo / "large.bin").write_bytes(b"x" * 500)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        (self.repo / "package.json").write_text("build stamp\n", encoding="utf-8")
        first = self.capture(self.repo)
        self.restored = self.root / "restored"
        restore_checkpoint(self.repo, first.commit_oid, self.restored, **RUN)

    def capture(self, worktree: Path, **limits):
        return capture_checkpoint(worktree, stage="ui_review", config_version="1", **RUN, **limits)

    def test_a_restored_checkpoint_is_captured_again_without_writing_the_index(self):
        index = Path(git(self.restored, "rev-parse", "--path-format=absolute", "--git-path", "index"))
        before = index.read_bytes()
        again = self.capture(self.restored)
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual(git(self.repo, "show", f"{again.commit_oid}:working/package.json"), "build stamp")

    def test_an_unchanged_file_with_a_stale_timestamp_is_not_a_change(self):
        limits = {"max_file_bytes": 100, "max_total_bytes": 1000}  # large.bin is over the limit, and nobody changed it
        self.capture(self.restored, **limits)
        os.utime(self.repo / "large.bin", (1, 1))
        self.capture(self.repo, **limits)

    def test_an_index_change_by_another_process_is_still_refused(self):
        real = shared_checkpoint._fingerprint

        def staged_meanwhile(*args, **kwargs):
            git(self.restored, "add", "package.json")
            return real(*args, **kwargs)

        with patch.object(shared_checkpoint, "_fingerprint", staged_meanwhile), \
                self.assertRaisesRegex(ConcurrentWorktreeChange, "live Git index changed"):
            self.capture(self.restored)


if __name__ == "__main__":
    unittest.main()
