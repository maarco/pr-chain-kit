"""Shared state keeps steward previews isolated and acts coordinated."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "chain") not in sys.path:
    sys.path.insert(0, str(ROOT / "chain"))

import config  # noqa: E402
import steward  # noqa: E402
from shared_authority import GitPushRefStore, ResourceIdentity, ResourceKind, SharedAuthority  # noqa: E402


class SharedStateTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.remote = self.root / "authority.git"
        self.seed = self.root / "seed"
        self.clones = [self.root / "clone-a", self.root / "clone-b"]
        self._seed_remote()
        for clone in self.clones:
            self._run("git", "clone", "--quiet", str(self.remote), str(clone))
        self.old_shared_config = config.SHARED_CONFIG
        config.SHARED_CONFIG = {"shared": {"remote": "origin"}}
        self.addCleanup(setattr, config, "SHARED_CONFIG", self.old_shared_config)

    @staticmethod
    def _run(*args):
        return subprocess.run(args, text=True, capture_output=True, check=True)

    def _seed_remote(self):
        self._run("git", "init", "--bare", "--quiet", str(self.remote))
        self.seed.mkdir()
        self._run("git", "init", "--quiet", "-b", "main", str(self.seed))
        self._run("git", "-C", str(self.seed), "config", "user.name", "Test")
        self._run("git", "-C", str(self.seed), "config", "user.email", "test@example.invalid")
        self._run("git", "-C", str(self.seed), "commit", "--quiet", "--allow-empty", "-m", "seed")
        self._run("git", "-C", str(self.seed), "remote", "add", "origin", str(self.remote))
        self._run("git", "-C", str(self.seed), "push", "--quiet", "--set-upstream", "origin", "main")
        self._run("git", "--git-dir", str(self.remote), "symbolic-ref", "HEAD", "refs/heads/main")

    def _cfg(self, clone, mode="act"):
        cfg = config.Cfg()
        cfg.load(
            {
                "repo": {"slug": "sample/repo", "checkout": str(clone)},
                "accounts": {"authors": ["chain-bot"]},
                "steward": {"jobs": {"type_labels": mode}},
            },
            env={},
            near=ROOT,
            fallback=ROOT,
        )
        return cfg

    def test_dry_run_does_not_persist_shared_claim_cache_refs(self):
        authority = SharedAuthority(GitPushRefStore(self.clones[0]))
        authority.acquire(ResourceIdentity("sample/repo", ResourceKind.ISSUE, 1), "seed", "seed-run")
        row = {
            "number": 1,
            "title": "fix: shared issue",
            "labels": [],
            "author": {"login": "chain-bot"},
        }

        def runner(args, **kwargs):
            if args[:2] == ["label", "list"]:
                value = [{"name": name} for name in ("bug", "enhancement", "documentation")]
            elif args[:2] == ["issue", "list"]:
                value = [row]
            elif args[:2] == ["pr", "list"]:
                value = []
            else:
                raise AssertionError(args)
            return subprocess.CompletedProcess(["gh"], 0, json.dumps(value), "")

        steward.run(self._cfg(self.clones[0]), self.root / "work", dry_run=True, runner=runner)
        refs = self._run(
            "git", "-C", str(self.clones[0]), "for-each-ref", "--format=%(refname)",
            "refs/pr-chain-cache/steward",
        ).stdout.splitlines()
        self.assertEqual(refs, [])


if __name__ == "__main__":
    unittest.main()
