"""A refused Actions rerun must not strand the shared claim."""
import importlib
import importlib.machinery
import importlib.util
import json
import math
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
fixture_config = importlib.import_module("fixture_config")
shared_publisher = importlib.import_module("shared_publisher")
shared_authority = importlib.import_module("shared_authority")
GitPushRefStore = shared_authority.GitPushRefStore
ResourceIdentity = shared_authority.ResourceIdentity
SharedAuthority = shared_authority.SharedAuthority
PendingEffect = shared_publisher.PendingEffect
Publisher = shared_publisher.Publisher

HEAD = "a" * 40
RUN_ID = 51535381742
BAD = {"name": "ci/tests", "conclusion": "FAILURE",
       "detailsUrl": f"https://github.com/sample/repo/actions/runs/{RUN_ID}/job/22"}
CANCELLED = {"name": "ci/tests", "conclusion": "CANCELLED",
             "detailsUrl": f"https://github.com/sample/repo/actions/runs/{RUN_ID}/job/22"}


def load_controller(temp):
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(temp),
                      PR_CHAIN_WT_ROOT=str(Path(temp) / "wt"))
    loader = importlib.machinery.SourceFileLoader("issue788controller", str(ROOT / "bin/pr-chain"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    module.DRY = False
    module.REPO = "sample/repo"
    module.ledger = lambda **_row: None
    module.log = lambda *_args: None
    module.set_state = lambda *_args, **_kwargs: None
    module.LIM = {"prs_at_once": math.inf, "ci_wait_max_minutes": 45}
    return module


def completed_run(attempt=1, status="completed", conclusion="failure"):
    return {"id": RUN_ID, "run_attempt": attempt, "status": status, "conclusion": conclusion}


class RerunCallerTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.pc = load_controller(scratch.name)
        self.reruns = []
        self.real_sh = self.pc.sh

        def sh(*args, **_kwargs):
            self.reruns.append(args)
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        self.pc.sh = sh
        self.pc.gh_json = lambda *_args, **_kwargs: completed_run(status="in_progress", conclusion=None)
        self.pc.wait_ci = lambda *_args, **_kwargs: "GREEN"
        self.pc.batch_save = lambda _batch: None

    def test_ci_rerun_uses_a_fresh_active_or_green_run_instead_of_rerunning(self):
        for current in (completed_run(status="in_progress", conclusion=None),
                        completed_run(attempt=2, conclusion="success")):
            with self.subTest(current=current):
                self.reruns.clear()
                self.pc.gh_json = lambda *_args, _row=current, **_kwargs: _row
                with mock.patch.object(self.pc.time, "sleep", return_value=None):
                    self.assertTrue(self.pc.ci_rerun(788, HEAD, [BAD]))
                self.assertEqual(self.reruns, [])

    def test_cancelled_rerun_uses_a_fresh_active_or_green_run(self):
        for current in (completed_run(status="in_progress", conclusion=None),
                        completed_run(attempt=2, conclusion="success")):
            with self.subTest(current=current):
                self.reruns.clear()
                self.pc.gh_json = lambda *_args, _row=current, **_kwargs: _row
                with mock.patch.object(self.pc.kit, "latest_checks", return_value={"ci/tests": CANCELLED}):
                    self.assertTrue(self.pc.rerun_cancelled(788, HEAD, [CANCELLED]))
                self.assertEqual(self.reruns, [])

    def test_batch_retry_uses_a_fresh_active_or_green_run(self):
        diagnosis = {"run_id": RUN_ID, "run_attempt": 1, "run_status": "completed",
                     "run_url": f"https://github.com/sample/repo/actions/runs/{RUN_ID}",
                     "jobs": [{"name": "macOS", "runner_id": None, "labels": []}], "underlying": []}
        for current in (completed_run(status="in_progress", conclusion=None),
                        completed_run(attempt=2, conclusion="success")):
            with self.subTest(current=current):
                self.reruns.clear()
                self.pc.gh_json = lambda *_args, _row=current, **_kwargs: _row
                batch = {"pr": 788, "heads": {"1": HEAD}}
                result = self.pc.batch_retry_runner(batch, diagnosis, [])
                self.assertIn("runner_retry", result)
                self.assertEqual(self.reruns, [])

    def test_shared_shell_returns_a_reconciled_refusal_to_the_caller(self):
        argv = ["gh", "run", "rerun", str(RUN_ID), "-R", "sample/repo", "--failed"]
        refused = subprocess.CompletedProcess(argv, 1, "", "")
        with mock.patch.object(self.pc, "_shared_publish_gh", return_value=refused):
            result = self.real_sh(*argv)
        self.assertEqual(result.returncode, 1)

    def test_missing_run_does_not_crash_ci_rerun(self):
        self.pc.gh_json = lambda *_args, **_kwargs: (_ for _ in ()).throw(self.pc.github.NotFound("run missing", 404))
        self.pc.sh = lambda *_args, **_kwargs: types.SimpleNamespace(returncode=1, stdout="", stderr="")
        self.assertFalse(self.pc.ci_rerun(788, HEAD, [BAD]))

    def test_missing_run_does_not_crash_cancelled_rerun(self):
        self.pc.gh_json = lambda *_args, **_kwargs: (_ for _ in ()).throw(self.pc.github.NotFound("run missing", 404))
        self.pc.sh = lambda *_args, **_kwargs: types.SimpleNamespace(returncode=1, stdout="", stderr="")
        with mock.patch.object(self.pc.kit, "latest_checks", return_value={"ci/tests": CANCELLED}):
            self.assertFalse(self.pc.rerun_cancelled(788, HEAD, [CANCELLED]))

    def test_missing_run_does_not_crash_batch_retry(self):
        self.pc.gh_json = lambda *_args, **_kwargs: (_ for _ in ()).throw(self.pc.github.NotFound("run missing", 404))
        self.pc.sh = lambda *_args, **_kwargs: types.SimpleNamespace(returncode=1, stdout="", stderr="")
        self.pc.batch_rest_runner_failure = lambda batch, *_args: batch
        diagnosis = {"run_id": RUN_ID, "run_attempt": 1, "run_status": "completed",
                     "run_url": f"https://github.com/sample/repo/actions/runs/{RUN_ID}",
                     "jobs": [{"name": "macOS", "runner_id": None, "labels": []}], "underlying": []}
        batch = {"pr": 788, "heads": {"1": HEAD}}
        self.assertIn("runner_retry", self.pc.batch_retry_runner(batch, diagnosis, []))


class SharedRerunEffectTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.slug = "sample/repo"
        subprocess.run(["git", "init", "--bare", str(self.root / "origin")], check=True, capture_output=True)
        self.hosts = []
        for name in ("first", "second"):
            path = self.root / name
            subprocess.run(["git", "clone", str(self.root / "origin"), str(path)], check=True, capture_output=True)
            self.hosts.append(SharedAuthority(GitPushRefStore(path), verify_delay_seconds=0))
        self.snapshot = self.hosts[0].acquire(ResourceIdentity(self.slug, "pr", 788), "machine-a", "run-a")
        self.argv = ["gh", "run", "rerun", str(RUN_ID), "-R", self.slug, "--failed"]

    @staticmethod
    def api_row(row):
        return subprocess.CompletedProcess(["gh", "api"], 0, json.dumps(row), "")

    def publish_refusal(self, api_rows):
        rows = iter(api_rows)
        def read(*_args, **_kwargs):
            row = next(rows)
            if isinstance(row, Exception):
                raise row
            return self.api_row(row)
        with mock.patch("github.run", side_effect=read):
            return shared_publisher.publish_state_change(
                Publisher(self.hosts[0], self.snapshot), self.argv,
                lambda: subprocess.CompletedProcess(self.argv, 1, "", "run already rerun"),
                repo=self.slug, operation_id="issue-788-rerun",
            )

    def test_missing_run_during_shared_preflight_returns_refusal(self):
        missing = shared_publisher.github.NotFound("run missing", 404)
        with mock.patch("github.run", side_effect=missing):
            result = shared_publisher.publish_state_change(
                Publisher(self.hosts[0], self.snapshot), self.argv,
                lambda: self.fail("a missing run must not be dispatched"),
                repo=self.slug, operation_id="issue-788-missing-rerun",
            )
        self.assertEqual(result.returncode, 1)
        self.assertIsNone(self.hosts[0].read(self.snapshot.record.resource).record.pending_effect)

    def test_higher_attempt_confirms_a_refused_rerun_without_pending_effect(self):
        result = self.publish_refusal([completed_run(), completed_run(attempt=2, conclusion="success")])
        self.assertEqual(result.returncode, 0)
        self.assertIsNone(self.hosts[0].read(self.snapshot.record.resource).record.pending_effect)

    def test_same_attempt_records_the_refusal_without_pending_effect(self):
        result = self.publish_refusal([completed_run(), completed_run()])
        self.assertEqual(result.returncode, 1)
        record = self.hosts[0].read(self.snapshot.record.resource).record
        self.assertIsNone(record.pending_effect)
        self.assertNotIn("issue-788-rerun", record.effect_results)

    def test_dead_claim_pending_rerun_reconciles_by_attempt(self):
        with self.assertRaises(PendingEffect):
            self.publish_refusal([completed_run(), completed_run(attempt=None)])
        pending = self.hosts[1].read(self.snapshot.record.resource)
        self.assertEqual(pending.record.pending_effect["kind"], "github-run-rerun")
        self.assertEqual(pending.record.pending_effect["details"]["run_id"], RUN_ID)
        self.assertEqual(pending.record.pending_effect["details"]["run_attempt"], 1)
        with mock.patch("github.run", return_value=self.api_row(completed_run(attempt=2, conclusion="success"))):
            self.assertTrue(shared_publisher.reconcile_pending_publication(
                self.hosts[1], pending, {},
            ))
        self.assertIsNone(self.hosts[1].read(self.snapshot.record.resource).record.pending_effect)

    def test_dead_claim_pending_rerun_drops_when_attempt_is_unchanged(self):
        with self.assertRaises(PendingEffect):
            self.publish_refusal([completed_run(), completed_run(attempt=None)])
        pending = self.hosts[1].read(self.snapshot.record.resource)
        with mock.patch("github.run", return_value=self.api_row(completed_run())):
            self.assertTrue(shared_publisher.reconcile_pending_publication(
                self.hosts[1], pending, {},
            ))
        record = self.hosts[1].read(self.snapshot.record.resource).record
        self.assertIsNone(record.pending_effect)
        self.assertNotIn("issue-788-rerun", record.effect_results)

    def test_legacy_command_rerun_reconciles_by_attempt(self):
        with self.assertRaises(PendingEffect):
            Publisher(self.hosts[0], self.snapshot).command(
                self.argv,
                lambda: subprocess.CompletedProcess(self.argv, 1, "", "already rerun"),
                operation_id="old-rerun",
            )
        pending = self.hosts[1].read(self.snapshot.record.resource)
        self.assertEqual(pending.record.pending_effect["kind"], "github-command")
        def read(argv, **_kwargs):
            route = argv[1]
            if route.endswith("/attempts/1"):
                row = completed_run()
                row["run_started_at"] = "2020-01-01T00:00:00Z"
            elif route.endswith("/attempts/2"):
                row = completed_run(attempt=2, conclusion="success")
                row["run_started_at"] = "2099-01-01T00:00:00Z"
            else:
                row = completed_run(attempt=2, conclusion="success")
            return self.api_row(row)

        with mock.patch("github.run", side_effect=read):
            self.assertTrue(shared_publisher.reconcile_pending_publication(self.hosts[1], pending, {}))
        self.assertIsNone(self.hosts[1].read(self.snapshot.record.resource).record.pending_effect)

    def test_legacy_command_rerun_stays_pending_without_attempt_timestamps(self):
        with self.assertRaises(PendingEffect):
            Publisher(self.hosts[0], self.snapshot).command(
                self.argv,
                lambda: subprocess.CompletedProcess(self.argv, 1, "", "already rerun"),
                operation_id="old-rerun-missing-times",
            )
        pending = self.hosts[1].read(self.snapshot.record.resource)
        run = {"id": RUN_ID, "run_attempt": 2, "repository": {"full_name": self.slug}}

        def read(argv, **_kwargs):
            route = argv[1]
            row = {"workflow_runs": [run]} if "?per_page=100" in route else run
            return self.api_row(row)

        with mock.patch("github.run", side_effect=read):
            self.assertFalse(shared_publisher.reconcile_pending_publication(self.hosts[1], pending, {}))
        self.assertIsNotNone(self.hosts[1].read(self.snapshot.record.resource).record.pending_effect)

    def test_legacy_command_rerun_drops_unchanged_attempt(self):
        with self.assertRaises(PendingEffect):
            Publisher(self.hosts[0], self.snapshot).command(
                self.argv,
                lambda: subprocess.CompletedProcess(self.argv, 1, "", "already rerun"),
                operation_id="old-rerun",
            )
        pending = self.hosts[1].read(self.snapshot.record.resource)
        def read(argv, **_kwargs):
            route = argv[1]
            if route.endswith("?per_page=100"):
                row = completed_run(attempt=2)
            elif "/attempts/" in route:
                row = completed_run(attempt=int(route.rsplit("/", 1)[1]))
                row["run_started_at"] = "2020-01-01T00:00:00Z"
            else:
                row = completed_run(attempt=2)
            return self.api_row(row)

        with mock.patch("github.run", side_effect=read):
            self.assertTrue(shared_publisher.reconcile_pending_publication(self.hosts[1], pending, {}))
        record = self.hosts[1].read(self.snapshot.record.resource).record
        self.assertIsNone(record.pending_effect)
        self.assertNotIn("old-rerun", record.effect_results)

    def test_legacy_command_rerun_finds_run_after_first_page(self):
        with self.assertRaises(PendingEffect):
            Publisher(self.hosts[0], self.snapshot).command(
                self.argv,
                lambda: subprocess.CompletedProcess(self.argv, 1, "", "already rerun"),
                operation_id="old-rerun-page-two",
            )
        pending = self.hosts[1].read(self.snapshot.record.resource)
        first_page = [{"id": run_id, "run_attempt": 1} for run_id in range(900000, 900100)]

        def read(argv, **_kwargs):
            route = argv[1]
            if route.endswith("?per_page=100"):
                payload = {"workflow_runs": first_page}
            elif route.endswith("?per_page=100&page=2"):
                payload = {"workflow_runs": [completed_run()]}
            elif route.endswith(f"/actions/runs/{RUN_ID}"):
                payload = completed_run()
            else:
                raise AssertionError(route)
            return self.api_row(payload)

        with mock.patch("github.run", side_effect=read):
            self.assertTrue(shared_publisher.reconcile_pending_publication(self.hosts[1], pending, {}))
        record = self.hosts[1].read(self.snapshot.record.resource).record
        self.assertIsNone(record.pending_effect)


if __name__ == "__main__":
    raise SystemExit(unittest.main())
