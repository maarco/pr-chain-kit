"""A default branch beginning with dashes must remain fetchable by fold."""
import fixture_config  # noqa: I001
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FOLD = ROOT / "agent-kit/land/fold.py"


class FoldDashedDefaultBranch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "HOME": str(self.tmp),
        }
        self.up = self.tmp / "up.git"
        self.seed = self.tmp / "seed"
        self.train = self.tmp / "train"
        self.git(self.tmp, "init", "-q", "--bare", "--initial-branch=main", str(self.up))
        self.run_git(self.tmp, "clone", "-q", str(self.up), str(self.seed))
        self.git(self.seed, "checkout", "-q", "-b", "main")
        (self.seed / "README.md").write_text("base\n")
        self.git(self.seed, "add", "README.md")
        self.git(self.seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base")
        base = self.git(self.seed, "rev-parse", "HEAD")
        self.git(self.seed, "push", "-q", "origin", "HEAD:refs/heads/main")
        self.git(self.seed, "push", "-q", "origin", "HEAD:refs/heads/--foo")
        self.git(self.seed, "checkout", "-q", "-b", "feature")
        (self.seed / "feature.txt").write_text("feature\n")
        self.git(self.seed, "add", "feature.txt")
        self.git(self.seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "feature")
        head = self.git(self.seed, "rev-parse", "HEAD")
        self.git(self.seed, "push", "-q", "origin", "HEAD:refs/heads/feature")
        self.run_git(self.tmp, "clone", "-q", str(self.up), str(self.train))

        binary = self.tmp / "bin"
        binary.mkdir()
        gh = binary / "gh"
        gh.write_text('#!/bin/sh\ncat "$GH_STUB"\n')
        gh.chmod(0o755)
        stub = self.tmp / "pr.json"
        stub.write_text(json.dumps({
            "headRefName": "feature",
            "headRefOid": head,
            "state": "OPEN",
            "baseRefName": "--foo",
            "closingIssuesReferences": [],
        }))
        settings = json.loads(Path(fixture_config.__file__).with_name("test-settings.json").read_text())
        settings["repo"].update(slug="o/r", default_branch="--foo", checkout=str(self.train), import_guard="")
        settings["changelog"] = {"forbidden": ["CHANGELOG.md"], "fragment_dir": ""}
        settings["merge_checks"] = []
        self.fold_env = {
            **self.env,
            "PATH": f"{binary}:{os.environ['PATH']}",
            "GH_STUB": str(stub),
            "PR_CHAIN_CONFIG": fixture_config.make(settings),
            "KIT_TRAIN": str(self.train),
            "KIT_REPO": "o/r",
            "KIT_PYTHON": sys.executable,
        }
        self.base = base

    def git(self, cwd, *args):
        return self.run_git(cwd, *args).stdout.strip()

    def run_git(self, cwd, *args):
        return subprocess.run(
            ["git", *args], cwd=cwd, env=self.env, check=True, capture_output=True, text=True,
        )

    def test_fold_fetches_dashed_base_and_pull_request_branch(self):
        result = subprocess.run(
            [sys.executable, "-B", str(FOLD), "1"], env=self.fold_env,
            capture_output=True, text=True, check=False,
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.git(self.train, "rev-parse", "origin/--foo"), self.base)
        self.assertEqual(self.git(self.train, "rev-parse", "origin/feature"), self.git(self.seed, "rev-parse", "feature"))


if __name__ == "__main__":
    raise SystemExit(unittest.main())
