"""#1021: the tests of a closed merge group are cancelled, so the next group does not wait behind them."""
import hashlib
import importlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("prchain_1021", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

github = importlib.import_module("github")
shared_publisher = importlib.import_module("shared_publisher")
shared_authority = importlib.import_module("shared_authority")
shared_batch = importlib.import_module("shared_batch")
GitPushRefStore = shared_authority.GitPushRefStore
ResourceIdentity = shared_authority.ResourceIdentity
ResourceKind = shared_authority.ResourceKind
SharedAuthority = shared_authority.SharedAuthority
BatchPublisher = shared_batch.BatchPublisher
reconcile_pending_publication = shared_publisher.reconcile_pending_publication

COMMIT, BRANCH = "a" * 40, "merge-flow/batch-20260101-000000"
CONFIG = {"stage_labels": {}}


class ClosedGroupRuns(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        subprocess.run(["git", "init", "-q", "--bare", str(root / "origin")], check=True)
        subprocess.run(["git", "clone", "-q", str(root / "origin"), str(root / "host")], check=True, capture_output=True)
        self.authority = SharedAuthority(GitPushRefStore(root / "host"), verify_delay_seconds=0)
        claims = [self.authority.acquire(self.member(n), "machine-a", f"run-{n}") for n in (3, 4)]
        self.group = {"pr": 900, "branch": BRANCH, "commit": COMMIT, "base": "b" * 40, "heads": {"3": "c" * 40, "4": "d" * 40}}
        self.state, self.comments, self.cancelled, self.refuse, self.after_close = "OPEN", [], [], None, []
        self.logs, self.rows = [], []
        self.runs = [self.a_run(11, "queued"), self.a_run(12, "in_progress"), self.a_run(13, "completed")]
        self.jobs = {}
        for target, name, value in (
            (pc, "WORK", root), (pc, "LEDGER", root / "ledger.jsonl"), (pc, "STOPFILE", root / "STOP"), (pc, "DRY", False),
            (pc, "SHARED_BATCH_PUBLISHER", BatchPublisher(self.authority, claims)), (pc, "SHARED_BATCH_CONTEXT", None),
            (pc, "SHARED_OWNER", None), (pc.config, "SHARED_CONFIG", {"github": {}}),
            (pc, "_shared_batch_delete_branch", lambda *_a: None),
            (pc, "ledger", lambda **row: self.rows.append(row)), (pc, "log", self.logs.append), (github, "run", self.github)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def member(self, number):
        return ResourceIdentity(pc.CFG.slug, ResourceKind.PR, number)

    def a_run(self, number, status, **other):
        return {"id": number, "status": status, "head_sha": COMMIT, "head_branch": BRANCH, "name": f"tests {number}", **other}

    def github(self, args, *, input=None, check=False, **_more):
        """GitHub as pr-chain sees it. `refuse` answers a cancel request; a finished run refuses it by itself."""
        args = list(map(str, args))

        def answer(value="", code=0):
            text = value if isinstance(value, str) else json.dumps(value)
            if code and check:
                raise RuntimeError(text)
            return SimpleNamespace(returncode=code, stdout=text, stderr="")

        if args[:2] == ["run", "cancel"]:
            run = next(r for r in self.runs if str(r["id"]) == args[2])
            if self.refuse:
                return self.refuse(run, answer)
            if run["status"] == "completed":
                return answer("Cannot cancel a workflow run that is completed", 1)
            self.cancelled.append(run["id"])
            run["status"] = "completed"
            return answer()
        if args[:2] == ["pr", "close"]:
            self.state = "CLOSED"
            self.runs += self.after_close
            return answer()
        if args[:2] == ["pr", "comment"]:
            self.comments.append(args)
            return answer(f"https://github.com/{pc.REPO}/pull/900#issuecomment-1")
        if args[:2] == ["pr", "view"]:
            return answer({"state": self.state})
        path = next((a for a in args if a.startswith("repos/")), args[-1])
        if "/jobs" in path:
            rows = self.jobs.get(int(path.split("/runs/")[1].split("/")[0]), [])
            return answer({"total_count": len(rows), "jobs": rows})
        if "/actions/runs?" in path:
            rows = [r for r in self.runs if r["head_sha"] in path]
            return answer({"total_count": len(rows), "workflow_runs": rows})
        if "/actions/runs/" in path:
            return answer(next(r for r in self.runs if str(r["id"]) == path.rsplit("/", 1)[1]))
        if path.endswith("user"):
            return answer({"login": "bot"})
        return answer([])

    def close(self):
        return pc.batch_close(self.group, "Closed: #3 changed or left the batch; planning again.")

    def pending(self):
        return [self.authority.read(self.member(n)).record.pending_effect for n in (3, 4)]

    def test_the_unfinished_runs_of_a_closed_group_are_cancelled(self):
        self.assertTrue(self.close())
        self.assertEqual(self.state, "CLOSED")
        self.assertEqual(self.cancelled, [11, 12])
        self.assertEqual(self.pending(), [None, None])

    def test_only_runs_of_this_commit_and_branch_that_were_there_before_the_close(self):
        self.runs += [self.a_run(21, "queued", head_sha="f" * 40), self.a_run(22, "queued", head_branch="main")]
        self.after_close = [self.a_run(23, "queued")]  # a workflow that the close itself starts
        self.close()
        self.assertEqual(self.cancelled, [11, 12])

    def test_the_code_scan_of_the_group_is_cancelled_too(self):
        self.runs.append(self.a_run(24, "in_progress", head_branch="refs/pull/900/head"))
        self.close()
        self.assertEqual(self.cancelled, [11, 12, 24])

    def test_a_run_that_just_finished_refuses_and_blocks_nothing(self):
        def finished(run, answer):
            run["status"] = "completed"
            return answer("Cannot cancel a workflow run that is completed", 1)

        self.refuse = finished
        self.assertTrue(self.close())
        self.assertEqual(self.pending(), [None, None])

    def test_a_refused_cancel_of_a_run_that_goes_on_blocks_no_member(self):
        self.refuse = lambda run, answer: answer("HTTP 500", 1)
        self.assertTrue(self.close())
        self.assertEqual(self.pending(), [None, None])
        self.assertIn("batch-close", [row.get("stage") for row in self.rows])
        self.assertTrue([line for line in self.logs if "11" in line and "cancel" in line], self.logs)

    def test_a_lost_answer_blocks_no_member(self):
        def lost(run, answer):
            raise ConnectionError("no answer")

        self.refuse = lost
        self.assertTrue(self.close())
        self.assertEqual(self.pending(), [None, None])

    def test_a_cancel_that_the_rate_limit_refused_blocks_no_member(self):
        def limited(run, answer):
            raise github.Limited("core", time.time() + 60)

        self.refuse = limited
        self.assertTrue(self.close())
        self.assertEqual((self.state, self.cancelled), ("CLOSED", []))
        self.assertEqual(self.pending(), [None, None])
        self.assertTrue(any("run 11 is not cancelled" in line for line in self.logs), self.logs)

    def test_a_cancel_that_a_dead_lap_left_open_is_settled_by_the_next_one(self):
        self.runs[1]["status"] = "completed"
        argv = ["gh", "run", "cancel", "12", "-R", pc.REPO]
        details = shared_publisher._state_details(argv, pc.CFG.slug)
        self.assertIsNotNone(details, "a cancel has a state of its own")
        pc.SHARED_BATCH_PUBLISHER.authority.begin_effect(None, "cancel-12", "github-state", details)
        self.assertTrue(reconcile_pending_publication(self.authority, self.authority.read(self.member(3)), CONFIG))
        self.assertEqual(self.pending(), [None, None])

    def test_a_dead_lap_cancel_of_a_queued_run_is_retried(self):
        argv = ["gh", "run", "cancel", "11", "-R", pc.REPO]
        details = shared_publisher._state_details(argv, pc.CFG.slug)
        self.assertIsNotNone(details, "a cancel has a state of its own")
        material = pc.current_shared_operation_scope() + "\0" + json.dumps(list(map(str, argv)))
        operation_id = "batch:" + hashlib.sha256(material.encode()).hexdigest()
        pc.SHARED_BATCH_PUBLISHER.authority.begin_effect(None, operation_id, "github-state", details)

        self.assertTrue(reconcile_pending_publication(self.authority, self.authority.read(self.member(3)), CONFIG))
        with patch.object(github, "guard_for"):
            pc.sh(*argv)

        self.assertEqual(self.cancelled, [11])
        self.assertEqual(self.pending(), [None, None])

    def test_a_run_with_a_job_on_a_computer_of_our_own_is_left_alone(self):
        self.jobs[12] = [{"status": "in_progress", "labels": ["self-hosted", "macOS"]}]
        self.jobs[11] = [{"status": "queued", "labels": ["self-hosted", "macOS"]}, {"status": "in_progress", "labels": ["ubuntu-latest"]}]
        self.close()
        self.assertEqual(self.cancelled, [11])

    def test_unreadable_runs_do_not_stop_the_close(self):
        real = self.github

        def broken(args, **more):
            if any("/actions/runs" in str(a) for a in args):
                raise RuntimeError("HTTP 502")
            return real(args, **more)

        with patch.object(github, "run", broken):
            self.assertTrue(self.close())
        self.assertEqual((self.state, self.cancelled), ("CLOSED", []))

    def test_a_rate_limited_run_read_does_not_stop_the_close(self):
        real = github.run

        def limited(args, **more):
            if any("/actions/runs?" in str(a) for a in args):
                raise github.Limited("core", time.time() + 60)
            return real(args, **more)

        with patch.object(github, "run", limited):
            self.assertTrue(self.close())
        self.assertEqual((self.state, self.cancelled), ("CLOSED", []))
        self.assertTrue(any("workflow runs are unreadable" in line for line in self.logs), self.logs)

    def test_a_rate_limited_job_read_does_not_stop_the_close(self):
        real = github.run

        def limited(args, **more):
            if any("/jobs?" in str(a) for a in args):
                raise github.Limited("core", time.time() + 60)
            return real(args, **more)

        with patch.object(github, "run", limited):
            self.assertTrue(self.close())
        self.assertEqual((self.state, self.cancelled), ("CLOSED", []))
        self.assertTrue(any("run 11 is not cancelled" in line for line in self.logs), self.logs)

    def test_a_group_found_closed_is_cleaned_up_too(self):
        self.state = "CLOSED"
        with patch.object(pc, "batch_save"), patch.object(pc, "batch_strikes", return_value={"strikes": []}), \
                patch.object(pc, "batch_settle_red", side_effect=lambda b, _rows: b):
            pc.batch_open_step(dict(self.group), {}, {}, [], None, [])
        self.assertEqual(self.cancelled, [11, 12])

    def test_a_merged_group_keeps_its_runs(self):
        self.state = "MERGED"
        with patch.object(pc, "batch_landed"):
            pc.batch_open_step(dict(self.group), {}, {}, [], None, [])
        self.assertEqual(self.cancelled, [])

    def test_a_dry_run_cancels_nothing(self):
        with patch.object(pc, "DRY", True):
            self.assertTrue(self.close())
        self.assertEqual((self.state, self.cancelled), ("OPEN", []))

    def test_workflow_runs_after_the_first_api_page_are_cancelled(self):
        self.runs = [self.a_run(number, "queued") for number in range(1, 102)]
        run_pages = []
        cancelled = []
        real_sh = pc.sh

        def read_page(path):
            page = 2 if "page=2" in path else 1
            if path.startswith("?"):
                run_pages.append(page)
                return {"total_count": 101, "workflow_runs": self.runs[(page - 1) * 100:page * 100]}
            return {"total_count": 0, "jobs": []}

        def send(*args, **kwargs):
            if args[:3] == ("gh", "run", "cancel"):
                cancelled.append(int(args[3]))
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return real_sh(*args, **kwargs)

        with patch.object(pc, "_runs_once", read_page), patch.object(pc, "sh", send):
            self.assertTrue(self.close())

        self.assertEqual(run_pages, [1, 2])
        self.assertEqual(cancelled, list(range(1, 102)))

    def test_jobs_after_the_first_api_page_are_checked_before_cancel(self):
        self.runs = [self.a_run(11, "queued")]
        job_pages = []
        cancelled = []
        real_sh = pc.sh
        jobs = [{"status": "queued", "labels": ["ubuntu-latest"]} for _ in range(101)]

        def read_page(path):
            if path.startswith("?"):
                return {"total_count": 1, "workflow_runs": self.runs}
            page = 2 if "page=2" in path else 1
            job_pages.append(page)
            return {"total_count": 101, "jobs": jobs[(page - 1) * 100:page * 100]}

        def send(*args, **kwargs):
            if args[:3] == ("gh", "run", "cancel"):
                cancelled.append(int(args[3]))
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return real_sh(*args, **kwargs)

        with patch.object(pc, "_runs_once", read_page), patch.object(pc, "sh", send):
            self.assertTrue(self.close())

        self.assertEqual(job_pages, [1, 2])
        self.assertEqual(cancelled, [11])

    def test_rate_limited_cancel_status_read_drops_the_batch_effect(self):
        self.refuse = lambda _run, _answer: (_ for _ in ()).throw(ConnectionError("reply lost"))
        real_run = github.run

        def limited_status_read(args, **kwargs):
            if args[:2] == ["api", f"repos/{pc.CFG.slug}/actions/runs/11"]:
                raise github.Limited("core", int(time.time()) + 60)
            return real_run(args, **kwargs)

        guard = SimpleNamespace(check=lambda *_args, **_kwargs: None)
        with patch.object(github, "run", limited_status_read), patch.object(github, "guard_for", return_value=guard):
            self.assertTrue(self.close())
        self.assertEqual(self.pending(), [None, None])

        batch_authority = pc.SHARED_BATCH_PUBLISHER.authority
        status = batch_authority.begin_effect(
            None, "after-rate-limited-cancel", "github-state",
            {"repository": pc.CFG.slug, "action": "close", "number": 901},
        )
        self.assertTrue(status.started)
        batch_authority.drop_effect(None, "after-rate-limited-cancel")

    def test_rate_limited_run_cancel_replay_drops_the_batch_effect(self):
        argv = ["gh", "run", "cancel", "11", "-R", pc.REPO]
        details = shared_publisher._state_details(argv, pc.CFG.slug)
        self.assertIsNotNone(details)
        batch_authority = pc.SHARED_BATCH_PUBLISHER.authority
        batch_authority.begin_effect(None, "cancel-11-rate-limited-replay", "github-state", details)
        real_run = github.run

        def limited_status_read(args, **kwargs):
            if args[:2] == ["api", f"repos/{pc.CFG.slug}/actions/runs/11"]:
                raise github.Limited("core", int(time.time()) + 60)
            return real_run(args, **kwargs)

        with patch.object(github, "run", limited_status_read):
            self.assertTrue(reconcile_pending_publication(
                self.authority, self.authority.read(self.member(3)), CONFIG
            ))
        self.assertEqual(self.pending(), [None, None])


if __name__ == "__main__":
    unittest.main()
