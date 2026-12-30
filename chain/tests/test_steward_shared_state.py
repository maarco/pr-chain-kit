"""Shared state keeps steward previews isolated and acts coordinated."""
import importlib
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from threading import Barrier, BrokenBarrierError

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "chain") not in sys.path:
    sys.path.insert(0, str(ROOT / "chain"))

config = importlib.import_module("config")
steward = importlib.import_module("steward")
shared_authority = importlib.import_module("shared_authority")
GitPushRefStore = shared_authority.GitPushRefStore
ResourceIdentity = shared_authority.ResourceIdentity
ResourceKind = shared_authority.ResourceKind
SharedAuthority = shared_authority.SharedAuthority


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
            "state": "OPEN",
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

    def test_report_does_not_persist_shared_claim_cache_refs(self):
        authority = SharedAuthority(GitPushRefStore(self.clones[0]))
        authority.acquire(ResourceIdentity("sample/repo", ResourceKind.ISSUE, 4), "seed", "seed-run")
        row = {
            "number": 4,
            "state": "OPEN",
            "title": "fix: report issue",
            "labels": [],
            "author": {"login": "chain-bot"},
        }

        def runner(args, **_kwargs):
            if args[:2] == ["label", "list"]:
                value = [{"name": name} for name in ("bug", "enhancement", "documentation")]
            elif args[:2] == ["issue", "list"]:
                value = [row]
            elif args[:2] == ["pr", "list"]:
                value = []
            else:
                raise AssertionError(args)
            return subprocess.CompletedProcess(["gh"], 0, json.dumps(value), "")

        steward.run(self._cfg(self.clones[0], mode="report"), self.root / "work-report", runner=runner)
        refs = self._run(
            "git", "-C", str(self.clones[0]), "for-each-ref", "--format=%(refname)",
            "refs/pr-chain-cache/steward",
        ).stdout.splitlines()
        self.assertEqual(refs, [])

    def test_report_reads_shared_claims_from_a_direct_remote_url(self):
        config.SHARED_CONFIG = {"shared": {"remote": str(self.remote)}}
        row = {
            "number": 6,
            "state": "OPEN",
            "title": "fix: report with a remote URL",
            "labels": [],
            "author": {"login": "chain-bot"},
        }

        def runner(args, **_kwargs):
            if args[:2] == ["label", "list"]:
                value = [{"name": name} for name in ("bug", "enhancement", "documentation")]
            elif args[:2] == ["issue", "list"]:
                value = [row]
            elif args[:2] == ["pr", "list"]:
                value = []
            else:
                raise AssertionError(args)
            return subprocess.CompletedProcess(["gh"], 0, json.dumps(value), "")

        result = steward.run(
            self._cfg(self.clones[0], mode="report"), self.root / "work-remote-url", runner=runner
        )

        self.assertEqual(result["items"][0]["status"], "report")

    def test_act_passes_from_distinct_workdirs_coordinate_through_shared_claims(self):
        row = {
            "number": 2,
            "state": "OPEN",
            "title": "fix: concurrent stewards",
            "labels": [],
            "comments": [],
            "author": {"login": "chain-bot"},
        }
        list_barrier = Barrier(2)
        view_barrier = Barrier(2)
        lock = threading.Lock()
        writes = []
        errors = []
        results = []

        def runner(args, **_kwargs):
            if args[:2] == ["label", "list"]:
                value = [{"name": name} for name in ("bug", "enhancement", "documentation")]
            elif args[:2] == ["issue", "list"]:
                with lock:
                    value = [{**row, "labels": [dict(label) for label in row["labels"]]}]
                list_barrier.wait(timeout=2)
            elif args[:2] == ["pr", "list"]:
                value = []
            elif args[:2] == ["issue", "view"]:
                with lock:
                    value = {**row, "labels": [dict(label) for label in row["labels"]]}
                try:
                    view_barrier.wait(timeout=0.2)
                except BrokenBarrierError:
                    pass
            elif args[:2] == ["issue", "edit"]:
                label = args[args.index("--add-label") + 1]
                with lock:
                    if label not in {entry["name"] for entry in row["labels"]}:
                        row["labels"].append({"name": label})
                    writes.append(("label", label))
                value = None
            elif args[:2] == ["issue", "comment"]:
                with lock:
                    writes.append(("comment", args[args.index("--body") + 1]))
                value = None
            else:
                raise AssertionError(args)
            return subprocess.CompletedProcess(["gh"], 0, json.dumps(value), "")

        def act(index):
            try:
                results.append(
                    steward.run(
                        self._cfg(self.clones[index]),
                        self.root / f"work-{index}",
                        runner=runner,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - assert worker exceptions after joining
                errors.append(exc)

        workers = [threading.Thread(target=act, args=(index,)) for index in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=5)

        self.assertFalse(any(worker.is_alive() for worker in workers), "steward pass did not finish")
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual([write[0] for write in writes].count("comment"), 1)

    def test_live_steward_claim_is_kept_while_view_is_blocked(self):
        config.SHARED_CONFIG = {
            "shared": {
                "remote": "origin",
                "heartbeat_interval_seconds": 0.1,
                "missed_heartbeat_count": 1,
            }
        }
        row = {
            "number": 5,
            "state": "OPEN",
            "title": "fix: keep an active claim",
            "labels": [],
            "comments": [],
            "author": {"login": "chain-bot"},
        }
        view_entered = threading.Event()
        allow_view = threading.Event()
        writes = []
        errors = []
        lock = threading.Lock()

        class DelayedGitHub:
            def __init__(self, pause_view=False):
                self.pause_view = pause_view

            def run(self, args, **_kwargs):
                if args[:2] == ["label", "list"]:
                    value = [{"name": name} for name in ("bug", "enhancement", "documentation")]
                elif args[:2] == ["issue", "list"]:
                    value = [{**row, "labels": [dict(label) for label in row["labels"]]}]
                elif args[:2] == ["pr", "list"]:
                    value = []
                elif args[:2] == ["issue", "view"]:
                    value = {
                        **row,
                        "labels": [dict(label) for label in row["labels"]],
                        "comments": [dict(comment) for comment in row["comments"]],
                    }
                    if self.pause_view:
                        view_entered.set()
                        if not allow_view.wait(timeout=5):
                            raise AssertionError("the first pass was not released")
                elif args[:2] == ["issue", "comment"]:
                    body = args[args.index("--body") + 1]
                    with lock:
                        writes.append(("comment", body))
                        row["comments"].append({"author": {"login": "chain-bot"}, "body": body})
                    value = None
                elif args[:2] == ["issue", "edit"]:
                    label = args[args.index("--add-label") + 1]
                    with lock:
                        writes.append(("label", label))
                    value = None
                else:
                    raise AssertionError(args)
                return subprocess.CompletedProcess(["gh"], 0, json.dumps(value), "")

        results = []

        def first_pass():
            try:
                results.append(
                    steward.run(
                        self._cfg(self.clones[0]),
                        self.root / "work-live-a",
                        runner=DelayedGitHub(pause_view=True).run,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - assert worker errors after joining
                errors.append(exc)

        worker = threading.Thread(target=first_pass)
        worker.start()
        self.assertTrue(view_entered.wait(timeout=5), "first pass did not reach its fresh view")

        other_cfg = self._cfg(self.clones[1])
        other_work = self.root / "work-live-b"
        first_retry = steward.run(other_cfg, other_work, runner=DelayedGitHub().run)
        time.sleep(0.15)
        second_retry = steward.run(other_cfg, other_work, runner=DelayedGitHub().run)
        allow_view.set()
        worker.join(timeout=5)

        self.assertFalse(worker.is_alive(), "first pass did not finish")
        self.assertEqual([write[0] for write in writes].count("comment"), 1)
        self.assertEqual(first_retry["items"][0]["status"], "skip_shared_claim")
        self.assertEqual(second_retry["items"][0]["status"], "skip_shared_claim")
        self.assertEqual(errors, [])

    def test_later_pass_recovers_an_interrupted_steward_claim(self):
        config.SHARED_CONFIG = {
            "shared": {
                "remote": "origin",
                "heartbeat_interval_seconds": 0.1,
                "missed_heartbeat_count": 1,
            }
        }
        clone = self.clones[0]
        authority = SharedAuthority(GitPushRefStore(clone))
        resource = ResourceIdentity("sample/repo", ResourceKind.ISSUE, 3)
        authority.acquire(resource, "steward", "steward-interrupted-run")
        observer = SharedAuthority.from_config(config.SHARED_CONFIG, clone)
        observer.observe_staleness(resource)
        time.sleep(0.15)
        row = {
            "number": 3,
            "state": "OPEN",
            "title": "fix: recover an interrupted act",
            "labels": [],
            "comments": [],
            "author": {"login": "chain-bot"},
        }
        writes = []

        def runner(args, **_kwargs):
            if args[:2] == ["label", "list"]:
                value = [{"name": name} for name in ("bug", "enhancement", "documentation")]
            elif args[:2] == ["issue", "list"]:
                value = [row]
            elif args[:2] == ["pr", "list"]:
                value = []
            elif args[:2] == ["issue", "view"]:
                value = row
            elif args[:2] in (["issue", "edit"], ["issue", "comment"]):
                writes.append(args[1])
                value = None
            else:
                raise AssertionError(args)
            return subprocess.CompletedProcess(["gh"], 0, json.dumps(value), "")

        work = self.root / "work-recovery"
        later = steward.run(self._cfg(clone), work, runner=runner)
        self.assertEqual(later["items"][0]["status"], "labeled")
        self.assertEqual(writes.count("comment"), 1)


if __name__ == "__main__":
    unittest.main()
