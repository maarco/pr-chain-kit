"""#943: doctor and the clean-up leave a pull request alone while a job of another process works on it.

Real git and a real second process; GitHub, the loop check and the janitor are stand-ins."""
import fixture_config  # noqa: I001
import importlib
import importlib.machinery
import importlib.util
import json
import os
import select
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "chain"))
shared_activity = importlib.import_module("shared_activity")

loader = importlib.machinery.SourceFileLoader("issue943_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

PR = 7


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   check=True, capture_output=True)


class DoctorLeavesLiveJobsAlone(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        checkout, self.work, wt_root = root / "checkout", root / "work", root / "wt"
        checkout.mkdir()
        git(checkout, "init", "-q")
        git(checkout, "commit", "-q", "--allow-empty", "-m", "first")
        self.stage = self.work / "prs" / str(PR) / "r1-review"
        self.stage.mkdir(parents=True)
        self.folder = wt_root / f"pr-{PR}-r1-review"
        git(checkout, "worktree", "add", "-q", "--detach", str(self.folder), "HEAD")
        for name, value in {"WORK": self.work, "WT_ROOT": wt_root, "CHECKOUT": checkout, "CLAIMS": self.work / "claims",
                            "LEDGER": self.work / "ledger.jsonl", "DOCTOR": self.work / "doctor.json",
                            "CODE_INDEX": root / "index", "DRY": False}.items():
            self.enterContext(patch.object(pc, name, value))
        self.enterContext(patch.object(pc, "gh_client", side_effect=OSError("offline")))
        self.enterContext(patch.object(pc, "loop_alive", return_value=True))
        self.enterContext(patch.object(pc, "run_janitor"))
        self.enterContext(patch.object(pc, "build_history", return_value=[]))
        self.state("running")

    def state(self, status):
        (self.stage.parent / "STATE.json").write_text(json.dumps({"status": status, "started": pc.now(), "head": "a" * 40}))

    def status(self):
        return json.loads((self.stage.parent / "STATE.json").read_text())["status"]

    def job(self, number=PR, kind="pr", pid=None):
        """Register a job the way a run does; without `pid` it belongs to another process, which lives until the test ends."""
        if pid is None:
            other = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
            self.addCleanup(other.wait)
            self.addCleanup(other.stdin.close)
            pid = other.pid
        entry = self.work / "active-runs" / f"{kind}-{number}.json"
        entry.parent.mkdir(exist_ok=True)
        entry.write_text(json.dumps({"kind": kind, "number": number, "generation": "g", "started": time.time(), "node": "review",
                                     "host": shared_activity.host_session(), "pid": pid,
                                     "process_start": shared_activity.process_start(pid)}))
        return entry

    def test_doctor_keeps_the_state_and_the_folder_of_a_running_job(self):
        self.job()
        rows = pc.doctor()
        self.assertEqual(self.status(), "running")
        self.assertTrue(self.folder.is_dir(), "the job needs its folder to hand in its result")
        self.assertEqual([r for r in rows if r["kind"] == "dead-chain"], [])

    def test_doctor_does_not_stop_a_job_registered_after_its_liveness_snapshot(self):
        original = getattr(pc, "job_elsewhere", lambda _number: False)
        registered = False

        def register_after_snapshot(number):
            nonlocal registered
            live = original(number)
            if not live and not registered:
                self.job()
                registered = True
            return live

        with patch.object(pc, "job_elsewhere", register_after_snapshot, create=True):
            pc.doctor()
        self.assertEqual(self.status(), "running")
        self.assertTrue(self.folder.is_dir(), "the job needs its folder to hand in its result")

    def test_doctor_keeps_a_job_during_start_run_before_owner_registration(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT / "chain/tests") + os.pathsep + str(ROOT / "chain") + os.pathsep + env.get("PYTHONPATH", "")
        code = """
import sys
from pathlib import Path
from types import SimpleNamespace
import test_issue_943_doctor_live_jobs as issue

pc = issue.pc
pc.WORK = Path(sys.argv[1])
def start_run(ctx, _args):
    ctx.pc.set_state(7, status="running", started=ctx.pc.now())
    print("running", flush=True)
    sys.stdin.read()
    raise SystemExit(0)
pc.chain_engine.chain_steps.STEPS["start_run"] = start_run
flow = {"start": "start_run", "nodes": {"start_run": {"do": "start_run", "next": {"ok": "DONE"}}}, "end_states": {"DONE": {}}}
try:
    pc.chain_engine.run(vars(pc), 7, SimpleNamespace(), flow=flow)
except SystemExit:
    pass
"""
        child = subprocess.Popen([sys.executable, "-B", "-c", code, str(self.work)], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, text=True, env=env)
        try:
            self.assertEqual(child.stdout.readline().strip(), "running")
            pc.doctor()
            self.assertEqual(self.status(), "running")
            self.assertTrue(self.folder.is_dir(), "the job needs its folder to hand in its result")
        finally:
            child.stdin.close()
            child.wait(timeout=10)
            child.stdout.close()

        code = """
import sys
from pathlib import Path
from types import SimpleNamespace
import test_issue_943_doctor_live_jobs as issue

pc = issue.pc
work = Path(sys.argv[1])
pc.WORK = work
original_mkdir = Path.mkdir
def denied(path, *args, **kwargs):
    if path == work / "active-runs":
        raise PermissionError("cannot publish active run")
    return original_mkdir(path, *args, **kwargs)
Path.mkdir = denied
def start_run(_ctx, _args):
    print("entered", flush=True)
    return "ok"
pc.chain_engine.chain_steps.STEPS["start_run"] = start_run
flow = {"start": "start_run", "nodes": {"start_run": {"do": "start_run", "next": {"ok": "DONE"}}}, "end_states": {"DONE": {}}}
try:
    pc.chain_engine.run(vars(pc), 7, SimpleNamespace(), flow=flow)
except OSError:
    print("registration-failed", flush=True)
"""
        child = subprocess.Popen([sys.executable, "-B", "-c", code, str(self.work)], stdout=subprocess.PIPE,
                                 text=True, env=env)
        try:
            self.assertEqual(child.stdout.readline().strip(), "registration-failed",
                             "a run with no published activity must stop before its first stage")
        finally:
            child.wait(timeout=10)
            child.stdout.close()

    def test_doctor_keeps_the_folder_while_a_job_begins_on_an_ended_pull_request(self):
        self.state("NO-VERDICT")  # a new job has its claim and its folder before it writes `running`
        self.job()
        pc.doctor()
        self.assertTrue(self.folder.is_dir())

    def test_clean_does_nothing_while_a_job_runs_also_with_force(self):
        self.job()
        self.assertEqual(pc.cleanup_pr(PR, force=True), 0)
        self.assertTrue(self.folder.is_dir())

    def test_clean_with_no_work_directory_is_a_noop(self):
        missing = self.work.parent / "missing-work"
        with patch.object(pc, "WORK", missing):
            self.assertEqual(pc.cleanup_pr(PR), 0)

    def test_cleanup_removes_leftovers_when_activity_directory_is_read_only(self):
        active = self.work / "active-runs"
        active.mkdir()
        active.chmod(0o555)
        try:
            self.assertEqual(pc.cleanup_pr(PR, force=True), 1)
            self.assertFalse(self.folder.exists())
        finally:
            active.chmod(0o755)

    def test_cleanup_leaves_leftovers_when_activity_directory_creation_fails(self):
        active = self.work / "active-runs"
        original_mkdir = Path.mkdir
        child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)

        def denied(path, *args, **kwargs):
            if path == active:
                raise PermissionError("activity directory cannot be created")
            return original_mkdir(path, *args, **kwargs)

        try:
            with patch.object(Path, "mkdir", denied):
                pc.doctor()
                self.assertEqual(self.status(), "running")
                self.assertEqual(pc.cleanup_pr(PR, force=True), 0)
            self.assertTrue(child.poll() is None)
            self.assertTrue(self.folder.is_dir())
        finally:
            child.stdin.close()
            child.wait(timeout=10)

    def test_cleanup_leaves_leftovers_when_activity_path_is_a_file(self):
        (self.work / "active-runs").write_text("stale data")
        self.assertEqual(pc.cleanup_pr(PR, force=True), 0)
        self.assertTrue(self.folder.is_dir())

    def test_cleanup_removes_leftovers_when_lock_path_is_a_directory(self):
        (self.work / "active-runs" / f".pr-{PR}.lock").mkdir(parents=True)
        self.assertEqual(pc.cleanup_pr(PR, force=True), 1)
        self.assertFalse(self.folder.exists())

    def test_cleanup_leaves_a_live_job_alone_when_lock_path_is_a_directory(self):
        self.job()
        (self.work / "active-runs" / f".pr-{PR}.lock").mkdir(parents=True)
        self.assertEqual(pc.cleanup_pr(PR, force=True), 0)
        self.assertTrue(self.folder.exists())

    def test_doctor_and_clean_leave_running_pr_alone_when_activity_lock_is_unreadable(self):
        active = self.work / "active-runs"
        active.mkdir()
        entry = self.job()
        original_open = Path.open
        original_access = os.access
        lock = active / f".pr-{PR}.lock"

        def denied_open(path, *args, **kwargs):
            if path in (entry, lock):
                raise PermissionError("activity lock is unreadable")
            return original_open(path, *args, **kwargs)

        def denied_access(path, mode):
            if Path(path) == active:
                return False
            return original_access(path, mode)

        with patch.object(Path, "open", denied_open), patch.object(os, "access", denied_access):
            pc.doctor()
            self.assertEqual(self.status(), "running")
            self.assertTrue(self.folder.is_dir())
            self.assertEqual(pc.cleanup_pr(PR, force=True), 0)
        with patch.object(Path, "open", denied_open):
            pc.doctor()
            self.assertEqual(self.status(), "running")
            self.assertTrue(self.folder.is_dir())
            self.assertEqual(pc.cleanup_pr(PR, force=True), 0)
        self.assertTrue(self.folder.is_dir())

    def test_a_job_that_died_is_still_repaired(self):
        entry = self.job()
        record = json.loads(entry.read_text())
        entry.write_text(json.dumps(record | {"process_start": "another start"}))  # the number was given to a new process
        rows = pc.doctor()
        self.assertEqual(self.status(), "STOPPED")
        self.assertFalse(self.folder.exists())
        self.assertEqual([r["pr"] for r in rows if r["kind"] == "dead-chain"], [PR])

    def test_a_report_changes_nothing_for_a_job_that_died(self):
        before = (self.stage.parent / "STATE.json").read_bytes()
        github = SimpleNamespace(prs=lambda **_kwargs: [{"number": PR, "labels": []}])
        with patch.object(pc, "gh_client", return_value=github):
            rows = pc.doctor(report_only=True)
        self.assertEqual([(row["kind"], row["action"]) for row in rows if row.get("pr") == PR],
                         [("dead-chain", "not changed (report only)")])
        self.assertEqual((self.stage.parent / "STATE.json").read_bytes(), before)
        self.assertFalse((self.work / "active-runs").exists())
        self.assertTrue(self.folder.exists())

    def test_a_job_registers_in_a_work_folder_that_does_not_exist_yet(self):
        work = self.work.parent / "first-run" / "work"
        with shared_activity.Activity(work) as activity:
            activity.update(SimpleNamespace(kind="pr", number=PR, generation="g"), "review")
            self.assertEqual([run["number"] for run in shared_activity.live_runs(work, strict=True)], [PR])

    def test_a_job_on_another_number_does_not_count(self):
        self.job(number=PR + 1)
        self.job(kind="issue")
        self.assertEqual(pc.cleanup_pr(PR), 1)
        self.assertFalse(self.folder.exists())

    def test_a_job_that_begins_during_the_clean_up_keeps_its_folder(self):
        second = self.folder.with_name(f"pr-{PR}-r2-review")
        git(pc.CHECKOUT, "worktree", "add", "-q", "--detach", str(second), "HEAD")
        remove = pc.drop_wt

        def remove_and_begin(*args, **options):
            remove(*args, **options)
            self.job()

        with patch.object(pc, "drop_wt", side_effect=remove_and_begin):
            self.assertEqual(pc.cleanup_pr(PR, force=True), 1)
        self.assertEqual(self.folder.exists() + second.exists(), 1)

    def test_a_job_that_begins_after_the_last_worktree_check_keeps_its_ui_output(self):
        bundle = self.work / "prs" / str(PR) / "r2-ui" / "stack" / "dist" / "bundle.js"
        remove = pc.drop_wt

        def remove_and_begin(*args, **options):
            remove(*args, **options)
            self.job()
            bundle.parent.mkdir(parents=True)
            bundle.write_text("in use")

        with patch.object(pc, "drop_wt", side_effect=remove_and_begin):
            self.assertEqual(pc.cleanup_pr(PR, force=True), 1)
        self.assertTrue(bundle.exists(), "cleanup removed a live UI job's build output")

    def test_live_job_registration_cannot_race_folder_removal(self):
        remove = pc.drop_wt
        child = None
        registered_before_remove = []
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT / "chain") + os.pathsep + env.get("PYTHONPATH", "")
        code = """
import sys
from pathlib import Path
from types import SimpleNamespace
import shared_activity

work = Path(sys.argv[1])
activity = shared_activity.Activity(work)
write_json = shared_activity.write_json_atomic
def announce_write(path, record):
    print("writing", flush=True)
    write_json(path, record)
shared_activity.write_json_atomic = announce_write
print("ready", flush=True)
activity.update(SimpleNamespace(kind="pr", number=7, generation="g"), "review")
print("registered", flush=True)
sys.stdin.read()
activity.clear()
"""

        def register_then_remove(*args, **options):
            nonlocal child
            child = subprocess.Popen([sys.executable, "-B", "-c", code, str(self.work)], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True, env=env)
            self.assertEqual(child.stdout.readline().strip(), "ready")
            ready, _, _ = select.select([child.stdout], [], [], 5)
            if ready:
                self.assertEqual(child.stdout.readline().strip(), "writing")
                self.assertEqual(child.stdout.readline().strip(), "registered")
                registered_before_remove.append(True)
            else:
                registered_before_remove.append(False)
            remove(*args, **options)

        try:
            with patch.object(pc, "drop_wt", side_effect=register_then_remove):
                self.assertEqual(pc.cleanup_pr(PR, force=True), 1)
            if not registered_before_remove[0]:
                self.assertEqual(child.stdout.readline().strip(), "writing")
                self.assertEqual(child.stdout.readline().strip(), "registered")
            self.assertTrue(any(run["kind"] == "pr" and run["number"] == PR for run in shared_activity.live_runs(self.work)))
            self.assertTrue(self.folder.exists() or not registered_before_remove[0],
                            "cleanup removed the folder after another process registered its live run")
        finally:
            if child is not None:
                child.stdin.close()
                child.wait(timeout=10)
                child.stdout.close()

    def test_a_job_tidies_up_after_itself(self):
        self.job(pid=os.getpid())
        self.assertEqual(pc.cleanup_pr(PR), 1)
        self.assertFalse(self.folder.exists())


if __name__ == "__main__":
    unittest.main()
