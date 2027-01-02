"""#1145: scheduled board diagnostics stay read-only and visibly fresh."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


pc = load("issue1145_chain", ROOT / "bin/pr-chain")
loop = load("issue1145_loop", ROOT / "bin/pr-chain-loop")
board = load("issue1145_board", ROOT / "bin/pr-chain-board")
doctor_report = pc.doctor_report


class DoctorFreshness(unittest.TestCase):
    def test_report_only_does_not_repair_state_or_clean_worktrees(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            state_dir = work / "prs" / "1"
            state_dir.mkdir(parents=True)
            state_path = state_dir / "STATE.json"
            state_path.write_text(json.dumps({"status": "AWAIT-HUMAN", "head": "head"}))
            original_state = state_path.read_bytes()

            class Client:
                @staticmethod
                def prs(**_kwargs):
                    return []

            forbidden = AssertionError("report-only doctor attempted a repair or cleanup")
            with (patch.object(pc, "WORK", work), patch.object(pc, "DOCTOR", work / "doctor.json"),
                  patch.object(pc, "pr_state_files", return_value=[state_path]), patch.object(pc, "gh_client", return_value=Client()),
                  patch.object(pc.chain_engine, "workflow_differences", return_value=[]), patch.object(pc, "system_temp_warning", return_value=None),
                  patch.object(pc, "github_lines", return_value=[]), patch.object(pc, "loop_alive", return_value=True),
                  patch.object(pc, "build_history", return_value=[]), patch.object(pc, "set_state", side_effect=forbidden),
                  patch.object(pc, "cleanup_pr", side_effect=forbidden), patch.object(pc, "run_janitor", side_effect=forbidden),
                  patch.object(pc, "migrate_build_failure", side_effect=forbidden), patch.object(pc, "sh", side_effect=forbidden),
                  patch.object(pc, "ledger", side_effect=forbidden)):
                rows = pc.doctor(report_only=True)

            self.assertEqual(state_path.read_bytes(), original_state)
            self.assertTrue(state_dir.exists())
            self.assertTrue(any(row["kind"] == "stale-state" and row["action"] == "not changed (report only)" for row in rows))
            self.assertTrue((work / "doctor.json").is_file())
            status = doctor_report.refresh_status(work)
            self.assertEqual((status["status"], status["return_code"]), ("success", 0))
            self.assertTrue(status.get("process_start"))

    def test_rate_limited_report_preserves_snapshot_and_marks_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            report = work / "doctor.json"
            previous = {"ts": "old snapshot", "rows": [
                {"pr": 42, "kind": "needs-you", "what": "AWAIT-HUMAN", "action": "none"},
            ]}
            report.write_text(json.dumps(previous))
            old = time.time() - doctor_report.REFRESH_INTERVAL_SECONDS - 1
            os.utime(report, (old, old))
            state_path = work / "prs" / "42" / "STATE.json"
            state_path.parent.mkdir(parents=True)
            state_path.write_text(json.dumps({"status": "AWAIT-HUMAN", "why": "waiting for maintainer"}))

            class Client:
                @staticmethod
                def prs(**_kwargs):
                    raise RuntimeError("rate limited")

            with (
                patch.object(pc, "WORK", work),
                patch.object(pc, "DOCTOR", report),
                patch.object(pc, "pr_state_files", return_value=[state_path]),
                patch.object(pc, "gh_client", return_value=Client()),
                patch.object(pc.chain_engine, "workflow_differences", return_value=[]),
                patch.object(pc, "system_temp_warning", return_value=None),
                patch.object(pc, "github_lines", return_value=[]),
                patch.object(pc, "loop_alive", return_value=True),
                patch.object(pc, "build_history", return_value=[]),
                self.assertRaisesRegex(SystemExit, "rate limited"),
            ):
                pc.doctor(report_only=True)

            self.assertEqual(json.loads(report.read_text()), previous)
            status = doctor_report.refresh_status(work)
            self.assertEqual((status["status"], status["return_code"]), ("failed", 1))
            snapshot = doctor_report.board_snapshot(work)
            self.assertTrue(snapshot["stale"])
            self.assertTrue(snapshot["refresh_failed"])
            self.assertNotIn("needs-you", [row["kind"] for row in snapshot["rows"]])
            self.assertIn("last refresh failed", snapshot["rows"][0]["action"])

    def test_old_snapshot_hides_actionable_rows_and_shows_age(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "2026-12-26T09:37:38", "rows": [
                {"pr": 3456, "kind": "needs-you", "what": "AWAIT-HUMAN", "action": "none"},
                {"kind": "workflow-differs", "what": "workflow differs", "action": "none"},
            ]}))
            now = time.time()
            stale = now - doctor_report.REFRESH_INTERVAL_SECONDS - 1
            os.utime(report, (stale, stale))
            snapshot = doctor_report.board_snapshot(work, now=now)

            self.assertTrue(snapshot["stale"])
            self.assertEqual(snapshot["age_seconds"], doctor_report.REFRESH_INTERVAL_SECONDS + 1)
            self.assertNotIn("needs-you", [row["kind"] for row in snapshot["rows"]])
            stale_row = next(row for row in snapshot["rows"] if row["kind"] == "diagnostics-stale")
            self.assertIn("5m old", stale_row["what"])
            self.assertEqual(snapshot["rows"][0]["kind"], "diagnostics-stale")

    def test_recent_needs_you_rows_are_reconciled_with_open_prs(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "recent", "rows": [
                {"pr": 42, "kind": "needs-you", "what": "AWAIT-HUMAN", "action": "none"},
                {"pr": 43, "kind": "needs-you", "what": "AWAIT-HUMAN", "action": "none"},
            ]}))
            fresh = time.time() - 60
            os.utime(report, (fresh, fresh))
            with (
                patch.object(board, "WORK", work), patch.object(board, "refresh_pick"),
                patch.object(board, "pick_cache", {"rows": [{"pr": 43}], "at": time.time(), "busy": False}),
                patch.object(board.shared_activity, "live_runs", return_value=[]),
                patch.object(board, "_procs", return_value=[]),
                patch.object(board.procs, "proc_cwds", return_value={}), patch.object(board, "log_lines", return_value=[]),
                patch.object(board, "ledger_rows", return_value=[]), patch.object(board, "model_limit_rows", return_value=[]),
                patch.object(board, "read_threads", return_value={}),
                patch.object(board.github, "paused_until", return_value=None),
                patch.object(board, "spend", return_value={"today": 0, "today_usd": 0, "today_runs": 0,
                                                               "today_missing": 0, "by_end": {}, "by_end_usd": {}}),
            ):
                state = board.state()

            active = {row.get("pr") for row in state["problems"] if row.get("kind") == "needs-you"}
            self.assertNotIn(42, active)
            self.assertIn(43, active)
            self.assertEqual(state["problems_open_prs_status"], "current")

    def test_unknown_open_pr_states_preserve_recent_needs_you_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "recent", "rows": [
                {"pr": 42, "kind": "needs-you", "what": "AWAIT-HUMAN", "action": "none"},
            ]}))
            fresh = time.time() - 60
            os.utime(report, (fresh, fresh))
            now = time.time()
            cases = [
                ("unavailable", {"rows": [], "at": 0, "busy": False, "valid": False, "failed": False}),
                ("refreshing", {"rows": [], "at": now, "busy": True, "valid": False, "failed": False}),
                ("stale", {"rows": [{"pr": 42}], "at": now - 181, "busy": False, "valid": True, "failed": False}),
                ("failed", {"rows": [{"pr": 42}], "at": now, "busy": False, "valid": False, "failed": True}),
                ("partial", {"rows": [{"pr": n} for n in range(1000, 1100)], "at": now,
                              "busy": False, "valid": True, "failed": False}),
            ]

            for status, cache in cases:
                with self.subTest(status=status):
                    with (
                        patch.object(board, "WORK", work),
                        patch.object(board, "refresh_pick"),
                        patch.object(board, "pick_cache", cache),
                        patch.object(board, "_procs", return_value=[]),
                        patch.object(board, "log_lines", return_value=[]),
                        patch.object(board, "ledger_rows", return_value=[]),
                        patch.object(board, "model_limit_rows", return_value=[]),
                        patch.object(board, "read_threads", return_value={}),
                        patch.object(board, "spend", return_value={
                            "today": 0, "today_usd": 0, "today_runs": 0, "today_missing": 0,
                            "by_end": {}, "by_end_usd": {},
                        }),
                        patch.object(board.shared_activity, "live_runs", return_value=[]),
                        patch.object(board.procs, "proc_cwds", return_value={}),
                        patch.object(board.github, "paused_until", return_value=None),
                    ):
                        state = board.state()

                active = {row.get("pr") for row in state["problems"] if row.get("kind") == "needs-you"}
                self.assertEqual(active, {42})
                self.assertEqual(state["problems_open_prs_status"], status)
                self.assertTrue(any(row.get("kind") == "diagnostics-unverified" for row in state["problems"]))

    def test_picker_refresh_records_failure_and_recovers_on_success(self):
        class ImmediateThread:
            def __init__(self, target, daemon=None):
                self.target = target

            def start(self):
                self.target()

        cache = {"rows": [{"pr": 99}], "at": 0, "busy": False, "valid": True, "failed": False}
        with (
            patch.object(board, "pick_cache", cache),
            patch.object(board.threading, "Thread", ImmediateThread),
            patch.object(board.subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout="")),
        ):
            board.refresh_pick()

        self.assertFalse(cache["valid"])
        self.assertTrue(cache["failed"])
        self.assertFalse(cache["busy"])
        self.assertEqual(cache["rows"], [{"pr": 99}])

        cache.update(at=0, busy=False)
        with (
            patch.object(board, "pick_cache", cache),
            patch.object(board.threading, "Thread", ImmediateThread),
            patch.object(board.subprocess, "run", return_value=SimpleNamespace(
                returncode=0, stdout="42 12 CLEAN UI owner current\n"
            )),
        ):
            board.refresh_pick()

        self.assertTrue(cache["valid"])
        self.assertFalse(cache["failed"])
        self.assertFalse(cache["busy"])
        self.assertEqual([row["pr"] for row in cache["rows"]], [42])

    def test_confirmed_empty_open_pr_list_removes_recent_needs_you_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "recent", "rows": [
                {"pr": 42, "kind": "needs-you", "what": "AWAIT-HUMAN", "action": "none"},
            ]}))
            fresh = time.time() - 60
            os.utime(report, (fresh, fresh))

            snapshot = doctor_report.board_snapshot(work, open_prs=set())

            self.assertEqual(snapshot["open_prs_status"], "current")
            self.assertNotIn("needs-you", [row["kind"] for row in snapshot["rows"]])

    def test_board_state_exposes_diagnostic_metadata(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(board, "WORK", Path(tmp)),
            patch.object(board, "refresh_pick"),
            patch.object(board, "pick_cache", {"rows": [], "at": time.time(), "busy": False, "valid": True}),
            patch.object(board, "_procs", return_value=[]),
            patch.object(board, "log_lines", return_value=[]),
            patch.object(board, "ledger_rows", return_value=[]),
            patch.object(board, "model_limit_rows", return_value=[]),
            patch.object(board, "read_threads", return_value={}),
            patch.object(board, "spend", return_value={
                "today": 0,
                "today_usd": 0,
                "today_runs": 0,
                "today_missing": 0,
                "by_end": {},
                "by_end_usd": {},
            }),
            patch.object(board.shared_activity, "live_runs", return_value=[]),
            patch.object(board.procs, "proc_cwds", return_value={}),
            patch.object(board.github, "paused_until", return_value=None),
        ):
            work = Path(tmp)
            stamp = "2026-12-26T09:37:38"
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": stamp, "rows": []}))
            stale = time.time() - doctor_report.REFRESH_INTERVAL_SECONDS - 1
            os.utime(report, (stale, stale))
            state = board.state()

            self.assertEqual(state["problems_ts"], stamp)
            self.assertGreaterEqual(state["problems_age_seconds"], doctor_report.REFRESH_INTERVAL_SECONDS)
            self.assertTrue(state["problems_stale"])

    def test_malformed_needs_you_pr_values_are_filtered(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "recent", "rows": [
                {"pr": [], "kind": "needs-you", "what": "malformed list", "action": "none"},
                {"pr": {"number": 42}, "kind": "needs-you", "what": "malformed object", "action": "none"},
                {"pr": True, "kind": "needs-you", "what": "malformed boolean", "action": "none"},
                {"pr": 42, "kind": "needs-you", "what": "AWAIT-HUMAN", "action": "none"},
            ]}))

            snapshot = doctor_report.board_snapshot(work, open_prs={42})

            self.assertEqual(
                [row["pr"] for row in snapshot["rows"] if row.get("kind") == "needs-you"],
                [42],
            )

    def test_snapshot_without_rows_is_invalid_and_never_current(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "old schema"}))
            snapshot = doctor_report.board_snapshot(work, now=time.time())

            self.assertTrue(snapshot["stale"])
            self.assertIsNone(snapshot["age_seconds"])
            self.assertEqual(snapshot["rows"][0]["kind"], "diagnostics-stale")
            self.assertIn("No diagnostic snapshot is available", snapshot["rows"][0]["what"])

    def test_read_only_refresh_recovers_malformed_previous_snapshot(self):
        class Client:
            @staticmethod
            def prs(**_kwargs):
                return []

        for previous in ("{broken json", "[]", "null", '"legacy"'):
            with self.subTest(previous=previous), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                report = work / "doctor.json"
                report.write_text(previous)
                with (
                    patch.object(pc, "WORK", work),
                    patch.object(pc, "DOCTOR", report),
                    patch.object(pc, "pr_state_files", return_value=[]),
                    patch.object(pc, "gh_client", return_value=Client()),
                    patch.object(pc.chain_engine, "workflow_differences", return_value=[]),
                    patch.object(pc, "system_temp_warning", return_value=None),
                    patch.object(pc, "github_lines", return_value=[]),
                    patch.object(pc, "loop_alive", return_value=True),
                    patch.object(pc, "build_history", return_value=[]),
                ):
                    pc.doctor(report_only=True)

                snapshot = json.loads(report.read_text())
                self.assertIsInstance(snapshot, dict)
                self.assertEqual(snapshot["rows"], [])
                self.assertEqual(doctor_report.refresh_status(work)["status"], "success")

    def test_failed_refresh_is_visible_even_while_last_snapshot_is_fresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "fresh", "rows": []}))
            now = time.time()
            fresh = now - 60
            os.utime(report, (fresh, fresh))
            (work / doctor_report.REFRESH_STATUS_NAME).write_text(json.dumps({
                "attempted_at": now - 10, "completed_at": now - 9, "return_code": 1, "status": "failed",
            }))

            snapshot = doctor_report.board_snapshot(work, now=now)

            self.assertFalse(snapshot["stale"])
            self.assertTrue(snapshot["refresh_failed"])
            failed_row = next(row for row in snapshot["rows"] if row["kind"] == "diagnostics-refresh-failed")
            self.assertIn("retry interval active", failed_row["action"])

    def test_legacy_failed_refresh_uses_completion_time_for_visibility_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            now = time.time()
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "old", "rows": []}))
            stale = now - doctor_report.REFRESH_INTERVAL_SECONDS - 1
            os.utime(report, (stale, stale))
            (work / doctor_report.REFRESH_STATUS_NAME).write_text(json.dumps({
                "completed_at": now - 10, "return_code": 1, "status": "failed",
            }))

            snapshot = doctor_report.board_snapshot(work, now=now)

            self.assertTrue(snapshot["refresh_failed"], snapshot)
            self.assertIn("retry interval active", snapshot["rows"][0]["action"])
            self.assertFalse(doctor_report.refresh_due(work, now, doctor_report.last_attempt(work), False))

    def test_slow_failed_refresh_uses_completion_time_as_last_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            now = time.time()
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "stale", "rows": []}))
            os.utime(report, (now - 301, now - 301))
            completed = now - 1
            (work / doctor_report.REFRESH_STATUS_NAME).write_text(json.dumps({
                "attempted_at": now - 360, "completed_at": completed, "return_code": 1, "status": "failed",
            }))

            last_attempt = doctor_report.last_attempt(work)

            self.assertEqual(last_attempt, completed)
            self.assertFalse(doctor_report.refresh_due(work, now, last_attempt, False))

    def test_dead_running_refresh_after_restart_is_failed_and_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            now = time.time()
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "stale", "rows": []}))
            attempted = now - 60
            (work / doctor_report.REFRESH_STATUS_NAME).write_text(json.dumps({
                "attempted_at": attempted, "completed_at": None, "return_code": None, "status": "running",
            }))

            self.assertFalse(doctor_report.refresh_due(work, now, doctor_report.last_attempt(work), False))
            snapshot = doctor_report.board_snapshot(work, now)

            self.assertTrue(snapshot["refresh_failed"])
            self.assertIn("last refresh failed", snapshot["rows"][0]["action"])
            self.assertIn("retry interval active", snapshot["rows"][0]["action"])

    def test_reused_live_pid_is_not_mistaken_for_refresh_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            now = time.time()
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "recent", "rows": []}))
            attempted = now - 60
            os.utime(report, (attempted, attempted))
            (work / doctor_report.REFRESH_STATUS_NAME).write_text(json.dumps({
                "attempted_at": attempted,
                "completed_at": None,
                "pid": os.getpid(),
                "process_start": "previous-doctor-child-start",
                "return_code": None,
                "status": "running",
            }))

            snapshot = doctor_report.board_snapshot(work, now)

            self.assertTrue(snapshot["refresh_failed"], snapshot)
            self.assertIn("last refresh failed", snapshot["rows"][0]["action"])

    def test_startup_failure_without_status_is_visible_on_existing_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "fresh", "rows": []}))
            old = time.time() - 1
            os.utime(report, (old, old))
            stop = work / "STOP"
            process = SimpleNamespace(pid=42, returncode=1, poll=lambda: 1)

            with (
                patch.object(loop, "WORK", work),
                patch.object(loop, "STOP", stop),
                patch.object(loop, "UPDATE_ROOT", None),
                patch.object(loop, "jobs_from_before", return_value={
                    "doctor-report": [process, work / "doctor-report.log", 0],
                }),
                patch.object(loop, "poll_budget", side_effect=stop.touch),
            ):
                loop.main()

            snapshot = doctor_report.board_snapshot(work, now=time.time())
            self.assertTrue(snapshot["refresh_failed"], snapshot)
            self.assertGreater(doctor_report.last_attempt(work), doctor_report.snapshot_mtime(work))

    def test_slow_failed_refresh_waits_before_retrying(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            now = 1000.0
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "stale", "rows": []}))
            os.utime(report, (now - 301, now - 301))
            (work / doctor_report.REFRESH_STATUS_NAME).write_text(json.dumps({
                "attempted_at": now - 360, "completed_at": now - 1, "return_code": 1, "status": "failed",
            }))
            process = SimpleNamespace(pid=42, returncode=1, poll=lambda: 1)
            stop = work / "STOP"
            commands = []
            clock = SimpleNamespace(time=lambda: now, monotonic=lambda: now, strftime=time.strftime,
                                    localtime=time.localtime, sleep=lambda _seconds: None)

            def spawn(_log, command, *_args, **_kwargs):
                commands.append(command)
                child = SimpleNamespace(pid=43, returncode=0, poll=lambda: 0)
                return child, 0

            with (
                patch.object(loop, "time", clock), patch.object(loop, "WORK", work), patch.object(loop, "STOP", stop),
                patch.object(loop, "UPDATE_ROOT", None),
                patch.object(loop, "jobs_from_before", return_value={
                    "doctor-report": [process, work / "doctor-report.log", 0],
                }),
                patch.object(loop, "spawn_logged_current", spawn), patch.object(loop, "poll_budget"),
                patch.object(loop, "chains_out", return_value=0), patch.object(loop, "start_pause", return_value=0),
                patch.object(loop, "threads", return_value=1), patch.object(loop, "resume_slot", return_value=None),
                patch.object(loop, "auto_slot", return_value=None), patch.object(loop, "looking", return_value=[]),
                patch.object(loop, "nap", side_effect=stop.touch), patch.object(loop, "say"),
            ):
                loop.main()

            self.assertNotIn("doctor", commands, commands)

    def test_lock_rejected_refresh_backs_off_before_retrying(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            now = 1000.0
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "stale", "rows": []}))
            os.utime(report, (now - 301, now - 301))
            process = SimpleNamespace(pid=42, returncode=loop.github.EX_LIMITED,
                                      poll=lambda: loop.github.EX_LIMITED)
            stop = work / "STOP"
            commands = []
            clock = SimpleNamespace(time=lambda: now, monotonic=lambda: now, strftime=time.strftime,
                                    localtime=time.localtime, sleep=lambda _seconds: None)

            def spawn(_log, command, *_args, **_kwargs):
                commands.append(command)
                if command == "batch-step":
                    return None
                child = SimpleNamespace(pid=43, returncode=0, poll=lambda: 0)
                return child, 0

            with (
                patch.object(loop, "time", clock), patch.object(loop, "WORK", work), patch.object(loop, "STOP", stop),
                patch.object(loop, "UPDATE_ROOT", None),
                patch.object(loop, "jobs_from_before", return_value={
                    "doctor-report": [process, work / "doctor-report.log", 0],
                }),
                patch.object(loop, "spawn_logged_current", spawn), patch.object(loop, "poll_budget"),
                patch.object(loop, "chains_out", return_value=0), patch.object(loop, "start_pause", return_value=0),
                patch.object(loop, "threads", return_value=1), patch.object(loop, "resume_slot", return_value=None),
                patch.object(loop, "auto_slot", return_value=None), patch.object(loop, "looking", return_value=[]),
                patch.object(loop, "nap", side_effect=stop.touch), patch.object(loop, "say"),
            ):
                loop.main()

            self.assertNotIn("doctor", commands, commands)

    def test_loop_starts_one_read_only_refresh_when_due(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            work.mkdir(exist_ok=True)
            process = SimpleNamespace(pid=42)
            running = {}
            with patch.object(loop, "WORK", work), patch.object(loop, "spawn_logged_current", return_value=(process, 0)) as spawn:
                attempt = loop.maybe_start_doctor_report(running, 0, now=1000)
                again = loop.maybe_start_doctor_report(running, attempt, now=1001)

            self.assertEqual(attempt, 1000)
            self.assertEqual(again, attempt)
            self.assertEqual(set(running), {"doctor-report"})
            spawn.assert_called_once()
            self.assertIn("--read-only", spawn.call_args.args)
            with patch.object(loop, "chains_out", return_value=0), patch.object(loop, "looking", return_value=[]):
                self.assertEqual(loop.threads_out(running), (0, 0))

    def test_due_refresh_during_rate_pause_is_visible_as_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            stop = work / "STOP"
            report = work / "doctor.json"
            report.write_text(json.dumps({"ts": "old", "rows": []}))
            stale = time.time() - doctor_report.REFRESH_INTERVAL_SECONDS - 1
            os.utime(report, (stale, stale))
            with (
                patch.object(loop, "WORK", work),
                patch.object(loop, "STOP", stop),
                patch.object(loop, "UPDATE_ROOT", None),
                patch.object(loop, "jobs_from_before", return_value={}),
                patch.object(loop, "poll_budget"),
                patch.object(loop, "chains_out", return_value=0),
                patch.object(loop, "start_pause", return_value=time.time() + 600),
                patch.object(loop, "nap", side_effect=lambda _seconds: stop.touch()),
                patch.object(loop, "spawn_logged_current") as spawn,
            ):
                loop.main()

            snapshot = doctor_report.board_snapshot(work)
            self.assertTrue(snapshot["refresh_failed"], snapshot)
            self.assertIn("last refresh failed", snapshot["rows"][0]["action"])
            spawn.assert_not_called()

    def test_read_only_refresh_lock_rejects_a_second_report(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(pc, "WORK", Path(tmp)), pc.doctor_report_lock() as first:
            self.assertTrue(first)
            with self.assertRaises(SystemExit) as caught:
                pc.doctor(report_only=True)
            self.assertEqual(caught.exception.code, pc.github.EX_LIMITED)
            self.assertFalse((Path(tmp) / "doctor.json").exists())

    def test_refresh_waits_for_the_interval_and_an_in_flight_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            report = work / "doctor.json"
            report.write_text(json.dumps({"rows": []}))
            now = time.time()
            fresh = now - 60
            os.utime(report, (fresh, fresh))

            self.assertFalse(doctor_report.refresh_due(work, now, 0, False))
            self.assertFalse(doctor_report.refresh_due(work, now, now - 10, False))
            self.assertFalse(doctor_report.refresh_due(work, now, 0, True))
            stale = now - doctor_report.REFRESH_INTERVAL_SECONDS - 1
            os.utime(report, (stale, stale))
            self.assertTrue(doctor_report.refresh_due(work, now, now - 400, False))

    def test_recent_invalid_snapshot_is_refreshed_immediately(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "doctor.json").write_text(json.dumps({"ts": "old schema"}))
            now = time.time()

            self.assertTrue(doctor_report.snapshot(work, now)["stale"])
            self.assertTrue(doctor_report.refresh_due(work, now, 0, False))
            self.assertFalse(doctor_report.refresh_due(work, now, now - 10, False))

    def test_oversized_refresh_timestamps_do_not_break_board_snapshot(self):
        for field in ("attempted_at", "completed_at"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                report = work / "doctor.json"
                report.write_text(json.dumps({"rows": []}))
                now = 1000
                stale = now - doctor_report.REFRESH_INTERVAL_SECONDS - 1
                os.utime(report, (stale, stale))
                (work / doctor_report.REFRESH_STATUS_NAME).write_text(
                    json.dumps({field: 10**400})
                )

                snapshot = doctor_report.board_snapshot(work, now=now)

                self.assertTrue(snapshot["stale"])
                self.assertEqual(snapshot["rows"][0]["kind"], "diagnostics-stale")
                self.assertEqual(snapshot["rows"][0]["action"], "refresh due")


if __name__ == "__main__":
    unittest.main()
