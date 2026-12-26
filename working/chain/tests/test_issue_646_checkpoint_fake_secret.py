"""Checkpoint capture should allow obvious fake secret fixtures."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared_checkpoint import CheckpointPolicyError, capture_checkpoint


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class CheckpointFakeSecretTest(unittest.TestCase):
    def make_repo(self, root: Path) -> Path:
        repo = root / "repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        git(repo, "config", "user.name", "test")
        git(repo, "config", "user.email", "test@example.invalid")
        (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
        git(repo, "add", "tracked.txt")
        git(repo, "commit", "-m", "base")
        return repo

    def capture(self, repo: Path):
        return capture_checkpoint(
            repo,
            repository="example/project",
            resource={"repository": "example/project", "kind": "pr", "number": 646},
            generation="generation-1",
            run_id="run-1",
            stage="BUILD",
            config_version="issue-646-test",
        )

    def test_staged_repeated_character_github_fixture_is_captured(self):
        with tempfile.TemporaryDirectory(prefix="issue-646-checkpoint-") as temporary:
            repo = self.make_repo(Path(temporary))
            content = "FAKE_KEY = 'ghp_" + "A" * 36 + "'\n"
            fixture = repo / "fixture.py"
            fixture.write_text(content, encoding="utf-8")
            git(repo, "add", "fixture.py")

            checkpoint = self.capture(repo)

            captured = subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo),
                    "show",
                    f"{checkpoint.commit_oid}:staged/fixture.py",
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            self.assertEqual(captured, content)

    def test_staged_repeated_character_aws_fixture_is_captured(self):
        with tempfile.TemporaryDirectory(prefix="issue-646-checkpoint-") as temporary:
            repo = self.make_repo(Path(temporary))
            content = "AWS_ACCESS_KEY_ID = 'AKIA" + "A" * 16 + "'\n"
            fixture = repo / "fixture.py"
            fixture.write_text(content, encoding="utf-8")
            git(repo, "add", "fixture.py")

            checkpoint = self.capture(repo)

            captured = subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo),
                    "show",
                    f"{checkpoint.commit_oid}:staged/fixture.py",
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            self.assertEqual(captured, content)

    def test_staged_varied_github_token_shape_is_still_rejected(self):
        with tempfile.TemporaryDirectory(prefix="issue-646-checkpoint-") as temporary:
            repo = self.make_repo(Path(temporary))
            fixture = repo / "fixture.py"
            fixture.write_text("ghp_" + "aB3" * 12 + "\n", encoding="utf-8")
            git(repo, "add", "fixture.py")

            with self.assertRaisesRegex(CheckpointPolicyError, "secret-like"):
                self.capture(repo)


if __name__ == "__main__":
    unittest.main()
