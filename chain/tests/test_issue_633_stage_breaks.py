"""Issue #633: repeated machine failures pause one stage across pull requests."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain/tests"))
fixture_config = importlib.import_module("fixture_config")

_BOOT = Path(tempfile.mkdtemp(prefix="issue633-boot-"))
os.environ.update(
    PR_CHAIN_CONFIG=fixture_config.path(),
    KIT_PYTHON=sys.executable,
    KIT_WORK=str(_BOOT / "work"),
    PR_CHAIN_WT_ROOT=str(_BOOT / "wt"),
)
loader = importlib.machinery.SourceFileLoader("pc633", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
sys.path.insert(0, str(ROOT / "chain"))
chain_engine = importlib.import_module("chain_engine")


class StageBreakTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="issue633-")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        pc.WORK = root / "work"
        pc.WORK.mkdir()
        pc.LEDGER = pc.WORK / "ledger.jsonl"
        pc.LOCKS = pc.WORK / "locks"
        pc.DRY = False
        pc.STOPFILE = pc.WORK / "STOP"
        pc.CFG.notify_cmd = "notify-fixture"
        pc.MACHINE_FAILURE_RETRY_SECONDS = 0
        pc.log = lambda *_args: None
        pc.set_shared_owner(None)
        self.notifications = []

        def fake_sh(*args, **_kwargs):
            if args[0] == "notify-fixture":
                self.notifications.append(args[1])
                return subprocess.CompletedProcess(args, 0, "", "")
            return subprocess.CompletedProcess(args, 0, "", "")

        pc.sh = fake_sh
        self.handler_calls = []

    def test_unreadable_breaker_state_finishes_as_recovery_retry(self):
        (pc.WORK / "stage-failures.json").write_text("{broken json", encoding="utf-8")

        self.assertEqual(self.run_stage(700, "pass", "review completed"), "RECOVERY-RETRY")
        self.assertEqual(self.handler_calls, [])

    def test_corrupt_breaker_state_does_not_abort_resume_scan(self):
        (pc.WORK / "stage-failures.json").write_text("{broken json", encoding="utf-8")
        state_file = pc.WORK / "prs" / "701" / "STATE.json"
        state_file.parent.mkdir(parents=True)
        state_file.write_text(json.dumps({"status": "RECOVERY-RETRY", "stage_failure_key": "a" * 16}), encoding="utf-8")
        logs = []

        with (
            mock.patch.object(pc, "pr_state_files", return_value=[state_file]),
            mock.patch.object(pc, "log", side_effect=logs.append),
            mock.patch.object(chain_engine.shared_steps, "init"),
            mock.patch.object(chain_engine.shared_steps, "remote_resume_candidates", return_value=[]),
        ):
            self.assertEqual(pc.shared_resume_all(SimpleNamespace()), [])

        self.assertTrue(any("stage failure state is unreadable" in message for message in logs))

    def test_malformed_breaker_row_stays_fail_closed(self):
        breaker_state = {
            "breakers": {
                "broken": {
                    "key": "broken",
                    "stage": "review",
                    "broken": True,
                    "affected_items": None,
                }
            }
        }
        (pc.WORK / "stage-failures.json").write_text(json.dumps(breaker_state), encoding="utf-8")

        self.assertEqual(
            pc.stage_failure_resume_decision("pr", 705, {"status": "RECOVERY-RETRY"}),
            {"allowed": False, "cleared": False, "probe": False},
        )
        self.assertEqual(pc.stage_failures.summaries(pc.WORK)[0]["affected_items"], [])

    def test_invalid_clear_time_cannot_unpark_a_waiter(self):
        breaker_state = {
            "breakers": {
                "broken": {
                    "key": "broken",
                    "stage": "review",
                    "broken": True,
                    "cleared_at": "not-a-timestamp",
                    "affected_items": [{"kind": "pr", "number": 706}],
                    "probe_item": {"kind": "pr", "number": 705},
                    "next_retry_at": 9999999999,
                }
            }
        }
        (pc.WORK / "stage-failures.json").write_text(json.dumps(breaker_state), encoding="utf-8")

        self.assertEqual(
            pc.stage_failure_resume_decision(
                "pr", 706, {"status": "RECOVERY-RETRY", "stage_failure_key": "broken"}
            ),
            {"allowed": False, "cleared": False, "probe": False},
        )

    def test_invalid_retry_time_does_not_abort_resume_scan(self):
        breaker_state = {
            "breakers": {
                "broken": {
                    "key": "broken",
                    "stage": "review",
                    "broken": True,
                    "affected_items": [{"kind": "pr", "number": 707}],
                    "probe_item": {"kind": "pr", "number": 707},
                    "next_retry_at": "tomorrow",
                }
            }
        }
        (pc.WORK / "stage-failures.json").write_text(json.dumps(breaker_state), encoding="utf-8")
        state_file = pc.WORK / "prs" / "707" / "STATE.json"
        state_file.parent.mkdir(parents=True)
        state_file.write_text(
            json.dumps({"status": "RECOVERY-RETRY", "stage_failure_key": "broken"}),
            encoding="utf-8",
        )

        with (
            mock.patch.object(pc, "pr_state_files", return_value=[state_file]),
            mock.patch.object(chain_engine.shared_steps, "init"),
            mock.patch.object(chain_engine.shared_steps, "remote_resume_candidates", return_value=[]),
        ):
            self.assertEqual(pc.shared_resume_all(SimpleNamespace()), [])

    def test_missing_breakers_bucket_does_not_abort_resume_scan(self):
        (pc.WORK / "stage-failures.json").write_text("{}", encoding="utf-8")
        state_file = pc.WORK / "prs" / "708" / "STATE.json"
        state_file.parent.mkdir(parents=True)
        state_file.write_text(
            json.dumps({"status": "RECOVERY-RETRY", "stage_failure_key": "a" * 16}),
            encoding="utf-8",
        )

        with (
            mock.patch.object(pc, "pr_state_files", return_value=[state_file]),
            mock.patch.object(chain_engine.shared_steps, "init"),
            mock.patch.object(chain_engine.shared_steps, "remote_resume_candidates", return_value=[]),
        ):
            self.assertEqual(pc.shared_resume_all(SimpleNamespace()), [])

    @staticmethod
    def flow():
        return {
            "start": "review",
            "nodes": {
                "review": {
                    "do": "issue_633_test_stage",
                    "next": {
                        "down": "STACK-DOWN",
                        "fail": "REVIEW-FAIL",
                        "pass": "PASS",
                    },
                }
            },
            "end_states": {
                "STACK-DOWN": {"group": "parked", "retryable": True},
                "STAGE-BROKEN": {"group": "parked"},
                "REVIEW-FAIL": {"group": "finished"},
                "PASS": {"group": "finished"},
            },
        }

    def run_stage(self, pr, outcome, reason):
        def handler(ctx, _args):
            self.handler_calls.append(pr)
            ctx.why = reason
            return outcome

        with mock.patch.dict(chain_engine.chain_steps.STEPS, {"issue_633_test_stage": handler}), mock.patch.dict(
            chain_engine.STEPS, {"issue_633_test_stage": handler}
        ):
            return chain_engine.run(
                vars(pc), pr, SimpleNamespace(), flow=self.flow()
            )

    def test_three_items_trip_once_and_a_success_resumes_waiters(self):
        for pr in (701, 702, 703):
            self.assertEqual(
                self.run_stage(
                    pr,
                    "down",
                    f"review provider authentication is not ready for PR #{pr}",
                ),
                "STACK-DOWN",
            )

        self.assertEqual(len(self.notifications), 1)
        notice = self.notifications[0]
        self.assertIn("review", notice.lower())
        self.assertIn("701", notice)
        self.assertIn("702", notice)
        self.assertIn("703", notice)
        self.assertIn("authentication", notice.lower())
        self.assertEqual(self.run_stage(704, "down", "same authentication failure"), "STAGE-BROKEN")
        self.assertEqual(self.handler_calls, [701, 702, 703])

        self.assertEqual(self.run_stage(703, "pass", "review completed"), "PASS")
        self.assertEqual(self.run_stage(704, "down", "same authentication failure"), "STACK-DOWN")
        self.assertEqual(len(self.notifications), 1)

    def test_three_different_reasons_do_not_break_a_stage(self):
        for pr, reason in zip((711, 712, 713), ("provider auth", "network timeout", "missing browser")):
            self.assertEqual(self.run_stage(pr, "down", reason), "STACK-DOWN")
        self.assertEqual(self.run_stage(714, "down", "another failure"), "STACK-DOWN")
        self.assertEqual(self.handler_calls, [711, 712, 713, 714])
        self.assertEqual(self.notifications, [])

    def test_long_distinct_reasons_do_not_share_a_truncated_identity(self):
        common = "review transport error: request failed; retry metadata unavailable; " * 12
        for pr, cause in zip((715, 716, 717), ("auth", "timeout", "bad response")):
            pc.stage_failures.record_failure(
                pc.WORK, "review", common + f"root cause {cause}", "pr", pr, "ERROR", now=pr
            )
        self.assertEqual(pc.stage_failures.summaries(pc.WORK), [])

    def test_future_dated_failures_do_not_count_inside_the_window(self):
        key = pc.stage_failures.failure_key("review", "auth unavailable")
        breaker_state = {
            "schema_version": 1,
            "breakers": {
                key: {
                    "key": key,
                    "stage": "review",
                    "broken": False,
                    "events": [
                        {"kind": "pr", "number": 799, "at": 1_000_000, "status": "ERROR"}
                    ],
                }
            },
        }
        (pc.WORK / "stage-failures.json").write_text(json.dumps(breaker_state), encoding="utf-8")

        for pr in (800, 801):
            pc.stage_failures.record_failure(
                pc.WORK, "review", "auth unavailable", "pr", pr, "ERROR", now=100
            )

        self.assertEqual(pc.stage_failures.summaries(pc.WORK), [])

    def test_non_machine_event_status_keeps_breaker_state_fail_closed(self):
        key = pc.stage_failures.failure_key("review", "auth unavailable")
        breaker_state = {
            "schema_version": 1,
            "breakers": {
                key: {
                    "key": key,
                    "stage": "review",
                    "reason": "auth unavailable",
                    "reason_display": "auth unavailable",
                    "broken": False,
                    "events": [
                        {"kind": "pr", "number": 799, "at": 100, "status": "PASS"}
                    ],
                }
            },
        }
        (pc.WORK / "stage-failures.json").write_text(json.dumps(breaker_state), encoding="utf-8")

        for pr in (800, 801):
            try:
                pc.stage_failures.record_failure(
                    pc.WORK, "review", "auth unavailable", "pr", pr, "ERROR", now=100
                )
            except RuntimeError:
                break

        summaries = pc.stage_failures.summaries(pc.WORK)
        self.assertTrue(any(row.get("state_invalid") for row in summaries))
        self.assertFalse(any(row.get("broken") for row in summaries))

    def test_clear_write_failure_does_not_downgrade_a_successful_probe(self):
        flow = self.flow()
        flow["end_states"]["RECOVERY-RETRY"] = {"group": "parked"}
        with mock.patch.object(self, "flow", return_value=flow):
            for pr in (701, 702, 703):
                self.assertEqual(self.run_stage(pr, "down", "shared auth unavailable"), "STACK-DOWN")

            original_save = pc.stage_failures._save
            calls = 0

            def fail_clear_write(work, data):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return original_save(work, data)
                raise OSError("disk full")

            with mock.patch.object(pc.stage_failures, "_save", side_effect=fail_clear_write):
                result = self.run_stage(703, "pass", "review completed")

        self.assertEqual(result, "PASS")

    def test_real_review_failures_do_not_trip_a_machine_breaker(self):
        for pr in (721, 722, 723, 724):
            self.assertEqual(self.run_stage(pr, "fail", "review found a code defect"), "REVIEW-FAIL")
        self.assertEqual(self.handler_calls, [721, 722, 723, 724])
        self.assertEqual(self.notifications, [])

    def test_agent_run_count_ignores_agent_work_in_machine_failed_runs(self):
        rows = [
            {
                "stage": "agent",
                "pr": 731,
                "run_id": "machine-run",
                "role": "review",
                "agent_invocation_id": "machine-invocation",
            },
            {"stage": "agent", "pr": 731, "run_id": "healthy-run", "role": "review"},
            {"stage": "agent", "pr": 731},
            {
                "stage": "machine-failure",
                "pr": 731,
                "run_id": "machine-run",
                "machine_stage": "review",
                "agent_invocation_id": "machine-invocation",
            },
        ]
        pc.LEDGER.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.assertEqual(pc.agent_run_count(731), 2)

    def test_successful_agent_stage_still_counts_when_later_stage_fails(self):
        rows = [
            {
                "stage": "agent",
                "pr": 731,
                "run_id": "chain-42",
                "role": "review",
                "workflow_stage": "review",
                "agent_invocation_id": "review-invocation",
            },
            {
                "stage": "agent",
                "pr": 731,
                "run_id": "chain-42",
                "role": "fix",
                "workflow_stage": "fix",
                "agent_invocation_id": "fix-invocation",
            },
            {
                "stage": "machine-failure",
                "pr": 731,
                "run_id": "chain-42",
                "machine_stage": "fix",
                "agent_invocation_id": "fix-invocation",
            },
        ]
        pc.LEDGER.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.assertEqual(pc.agent_run_count(731), 1)

    def test_machine_failed_ui_stage_does_not_count_but_earlier_review_does(self):
        rows = [
            {
                "stage": "agent",
                "pr": 732,
                "run_id": "ui-run",
                "role": "review",
                "workflow_stage": "review",
                "agent_invocation_id": "review-invocation",
            },
            {
                "stage": "agent",
                "pr": 732,
                "run_id": "ui-run",
                "role": "ui",
                "workflow_stage": "ui_review",
                "agent_invocation_id": "ui-invocation",
            },
            {
                "stage": "machine-failure",
                "pr": 732,
                "run_id": "ui-run",
                "machine_stage": "ui_review",
                "agent_invocation_id": "ui-invocation",
            },
        ]
        pc.LEDGER.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.assertEqual(pc.agent_run_count(732), 1)

    def test_machine_failure_excludes_only_the_failed_same_role_invocation(self):
        scenarios = (
            ("fix", ("fix", "fix")),
            ("land_fix", ("fix", "land_fix")),
        )
        for machine_stage, agent_stages in scenarios:
            for tagged in (False, True):
                with self.subTest(machine_stage=machine_stage, tagged=tagged):
                    rows = [
                        {"stage": "agent", "pr": 733, "run_id": "claim-1", "role": "review"}
                    ]
                    for index, agent_stage in enumerate(agent_stages):
                        agent_row = {
                            "stage": "agent",
                            "pr": 733,
                            "run_id": "claim-1",
                            "role": "fix",
                            "agent_invocation_id": f"invocation-{index}",
                        }
                        if tagged:
                            agent_row["workflow_stage"] = agent_stage
                        rows.append(agent_row)
                    rows.append(
                        {
                            "stage": "machine-failure",
                            "pr": 733,
                            "run_id": "claim-1",
                            "machine_stage": machine_stage,
                            "agent_invocation_id": f"invocation-{len(agent_stages) - 1}",
                        }
                    )
                    pc.LEDGER.write_text("".join(json.dumps(row) + "\n" for row in rows))
                    self.assertEqual(pc.agent_run_count(733), 2)

    def test_machine_failure_before_agent_start_preserves_prior_same_stage_run(self):
        pc.LEDGER.write_text(
            json.dumps(
                {
                    "stage": "agent",
                    "pr": 735,
                    "run_id": "claim-2",
                    "role": "fix",
                    "workflow_stage": "fix",
                    "agent_invocation_id": "successful-fix",
                }
            )
            + "\n"
        )
        owner = SimpleNamespace(kind="pr", number=735, run_id="claim-2")
        ctx = SimpleNamespace(
            shared=SimpleNamespace(owner=owner),
            node="fix",
            why="workflow step failed before agent start",
        )

        pc.stage_failure_ended(ctx, "RECOVERY-RETRY")

        self.assertEqual(pc.agent_run_count(735), 1)

    def test_broken_counted_stage_does_not_consume_retry(self):
        for pr in (751, 752, 753):
            pc.stage_failures.record_failure(
                pc.WORK,
                "fix",
                "shared worker unavailable",
                "pr",
                pr,
                "ERROR",
                now=pr,
                retry_delay_seconds=0,
            )
        seen = {}

        def handler(_ctx, _args):
            raise AssertionError("broken stage handler should not run")

        original_finish = chain_engine.shared_steps.finish

        def capture_counts(ctx, status, end):
            seen["fixes"] = ctx.counts["fixes"]
            return original_finish(ctx, status, end)

        flow = {
            "start": "fix",
            "nodes": {
                "fix": {
                    "do": "issue_633_test_stage",
                    "kind": "agent",
                    "count": "fixes",
                    "limit": "max_fixes",
                    "on_limit": "RESTING",
                    "next": {"ok": "PASS"},
                }
            },
            "limits": {"max_steps": {"value": 10}, "max_fixes": {"value": 2}},
            "end_states": {
                "PASS": {"group": "finished"},
                "RESTING": {"group": "parked"},
                "STAGE-BROKEN": {"group": "parked"},
            },
        }
        with (
            mock.patch.object(pc, "cap_stop", return_value=None),
            mock.patch.object(chain_engine.shared_steps, "finish", side_effect=capture_counts),
            mock.patch.dict(chain_engine.chain_steps.STEPS, {"issue_633_test_stage": handler}),
            mock.patch.dict(chain_engine.STEPS, {"issue_633_test_stage": handler}),
        ):
            result = chain_engine.run(vars(pc), 754, SimpleNamespace(), flow=flow)

        self.assertEqual(result, "STAGE-BROKEN")
        self.assertEqual(seen["fixes"], 0)

    def test_refused_second_agent_call_is_not_a_machine_failure(self):
        cap_calls = {}

        def cap_stop(pr):
            cap_calls[pr] = cap_calls.get(pr, 0) + 1
            return "total agent-run cap reached" if cap_calls[pr] == 3 else None

        def fake_worker(role, _model, _brief, _cwd, _outdir, pr, *_args, **_kwargs):
            pc.ledger(stage="agent", pr=pr, role=role)
            return {"rc": 0}

        def handler(ctx, _args):
            pc.run_agent("ui", "test-model", None, pc.WORK, pc.WORK, ctx.pr)
            pc.run_agent("ui", "test-model", None, pc.WORK, pc.WORK, ctx.pr)
            return "ok"

        flow = {
            "start": "ui_review",
            "nodes": {
                "ui_review": {
                    "do": "issue_633_test_stage",
                    "kind": "agent",
                    "next": {"ok": "PASS"},
                }
            },
            "end_states": {
                "PASS": {"group": "finished"},
                "RECOVERY-RETRY": {"group": "parked"},
                "NEEDS-PERSON": {"group": "parked"},
            },
        }
        with (
            mock.patch.object(pc, "cap_stop", side_effect=cap_stop),
            mock.patch.object(pc, "issue_budget_check"),
            mock.patch.object(pc, "_run_agent", side_effect=fake_worker),
            mock.patch.object(pc, "provider_for_model", return_value=(None, None)),
            mock.patch.object(pc.config, "make_stage_home", return_value=pc.WORK),
            mock.patch.object(pc.config, "remove_stage_home"),
            mock.patch.dict(chain_engine.chain_steps.STEPS, {"issue_633_test_stage": handler}),
            mock.patch.dict(chain_engine.STEPS, {"issue_633_test_stage": handler}),
        ):
            results = [
                chain_engine.run(vars(pc), pr, SimpleNamespace(), flow=flow)
                for pr in (741, 742, 743)
            ]

        self.assertEqual(results, ["NEEDS-PERSON"] * 3)
        self.assertEqual(pc.stage_failures.summaries(pc.WORK), [])
        self.assertEqual([pc.agent_run_count(pr) for pr in (741, 742, 743)], [1, 1, 1])

    def test_agent_ledger_row_records_its_workflow_stage(self):
        scope = getattr(pc, "workflow_stage_scope", None)
        if scope is None:
            pc.ledger(stage="agent", pr=734, role="fix")
        else:
            with scope("land_fix"):
                pc.ledger(stage="agent", pr=734, role="fix")

        row = json.loads(pc.LEDGER.read_text())
        self.assertEqual(row.get("workflow_stage"), "land_fix")
        self.assertIsInstance(row.get("agent_invocation_id"), str)


if __name__ == "__main__":
    unittest.main()
