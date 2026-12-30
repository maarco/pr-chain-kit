"""#1023: follow-up filing skips unavailable labels and cannot block its PR claim."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import unquote

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
os.environ.setdefault("PR_CHAIN_CONFIG", fixture_config.path())
loader = importlib.machinery.SourceFileLoader("prchain_issue_1023", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_issue_1023", loader))
loader.exec_module(pc)

shared_publisher = importlib.import_module("shared_publisher")
Publisher = shared_publisher.Publisher
reconcile_pending_command = shared_publisher.reconcile_pending_command
make_pr_claim_fixture = importlib.import_module("test_shared_checkpoint").make_pr_claim_fixture


class P3FollowupPublication(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (_, self.repo, self.resource, _, _, _, _, self.authority, _) = make_pr_claim_fixture(
            self.root / "remote", 1023
        )
        self.snapshot = self.authority.read(self.resource)
        self.owner = SimpleNamespace(
            authority=self.authority,
            snapshot=self.snapshot,
            resource=self.resource,
            kind="pr",
            number=1023,
            generation=self.snapshot.record.generation,
            run_id=self.snapshot.record.run_id,
            supervisor=None,
            publisher=Publisher(self.authority, self.snapshot),
        )
        self.labels = set()
        self.refused_labels = set()
        self.refuse_issue = False
        self.lose_issue_answer = False
        self.hide_issues_for_reads = 0
        self.issue_labels = []
        self.issues = []
        self.label_creates = []
        self.logs = []

        work = self.root / "work"
        work.mkdir()
        patches = (
            patch.object(pc, "WORK", work),
            patch.object(pc, "LEDGER", work / "ledger.jsonl"),
            patch.object(pc, "CFG", SimpleNamespace(slug=self.resource.repository, branch="main")),
            patch.object(pc, "REPO", self.resource.repository),
            patch.object(pc, "STOPFILE", work / "STOP"),
            patch.object(pc, "SHARED_BATCH_PUBLISHER", None),
            patch.object(pc, "_shared_owner_context", return_value=self.owner),
            patch.object(pc.config, "SHARED_CONFIG", {"github": {}}),
            patch.object(pc.github, "guard_for", return_value=SimpleNamespace(check=lambda _resource: None)),
            patch.object(pc.github, "run", self.github_run),
            patch.object(pc, "log", side_effect=self.logs.append),
        )
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def github_run(self, args, *, check=True, **_kwargs):
        argv = list(map(str, args))
        if argv[:2] == ["label", "create"]:
            label = argv[2]
            self.label_creates.append(label)
            if label in self.refused_labels:
                return subprocess.CompletedProcess(argv, 1, "", "label creation refused")
            self.labels.add(label)
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:2] == ["issue", "create"]:
            labels = [argv[index + 1] for index, value in enumerate(argv[:-1]) if value == "--label"]
            self.issue_labels.append(labels)
            if self.refuse_issue:
                return subprocess.CompletedProcess(argv, 1, "", "issue creation refused")
            body_path = Path(argv[argv.index("--body-file") + 1])
            body = body_path.read_text(encoding="utf-8")
            number = 200 + len(self.issues)
            url = f"https://github.com/{self.resource.repository}/issues/{number}"
            self.issues.append({
                "number": number,
                "html_url": url,
                "body": body,
                "user": {"login": "controller"},
            })
            if self.lose_issue_answer:
                self.lose_issue_answer = False
                self.hide_issues_for_reads = 1
                raise ConnectionError("issue was created, but its answer was lost")
            return subprocess.CompletedProcess(argv, 0, url + "\n", "")
        if argv[:2] == ["api", "user"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"login": "controller"}), "")
        if argv[:2] == ["api", "repos/sample/example/issues"] or (
            len(argv) > 1 and argv[1].startswith(f"repos/{self.resource.repository}/issues?")
        ):
            rows = self.issues
            if self.hide_issues_for_reads:
                self.hide_issues_for_reads -= 1
                rows = []
            return subprocess.CompletedProcess(argv, 0, json.dumps([rows]), "")
        if len(argv) > 1 and argv[1].startswith(f"repos/{self.resource.repository}/labels/"):
            label = unquote(argv[1].rsplit("/", 1)[1])
            if label not in self.labels:
                raise pc.github.NotFound("label not found", 404)
            return subprocess.CompletedProcess(argv, 0, json.dumps({"name": label}), "")
        raise AssertionError(f"unexpected GitHub command: {argv!r}")

    def run_followup(self, name="P3 bin/pr-chain:1 - an old finding - a test case - run the test"):
        verdict = self.root / "verdict.md"
        verdict.write_text(f"PASS\nFollow-up:\n- {name}\n", encoding="utf-8")
        with patch.object(pc, "bug_template", return_value=("", [])):
            pc.file_followups(1023, verdict)

    def test_missing_priority_label_is_created_before_one_issue_is_filed(self):
        self.run_followup()

        self.assertIn("priority/p3", self.labels)
        self.assertEqual(len(self.issues), 1)
        self.assertEqual(self.issue_labels, [["bug", "priority/p3"]])
        self.assertIsNone(self.authority.read(self.resource).record.pending_effect)

    def test_existing_followup_labels_are_reused_without_update(self):
        self.labels.update({"bug", "priority/p3"})

        self.run_followup()

        self.assertEqual(self.label_creates, [])
        self.assertEqual(len(self.issues), 1)
        self.assertEqual(self.issue_labels, [["bug", "priority/p3"]])

    def test_refused_priority_label_is_omitted_and_issue_is_still_filed(self):
        self.refused_labels.add("priority/p3")

        self.run_followup()

        self.assertEqual(len(self.issues), 1)
        self.assertEqual(self.issue_labels, [["bug"]])
        self.assertIsNone(self.authority.read(self.resource).record.pending_effect)

    def test_label_transport_error_is_omitted_and_issue_is_still_filed(self):
        original = pc.github.run

        def fail_bug_label(args, **kwargs):
            if list(args[:2]) == ["label", "create"] and args[2] == "bug":
                raise ConnectionError("label creation timed out")
            return original(args, **kwargs)

        with patch.object(pc.github, "run", side_effect=fail_bug_label):
            self.run_followup()

        self.assertEqual(len(self.issues), 1)
        self.assertEqual(self.issue_labels, [["priority/p3"]])
        self.assertIsNone(self.authority.read(self.resource).record.pending_effect)

    def test_refused_issue_is_logged_and_does_not_leave_a_pending_effect(self):
        self.refuse_issue = True

        self.run_followup()

        self.assertEqual(self.issues, [])
        self.assertIsNone(self.authority.read(self.resource).record.pending_effect)
        ledger = [json.loads(row) for row in (self.root / "work" / "ledger.jsonl").read_text().splitlines()]
        self.assertTrue(any(row.get("stage") == "followup-issue" and row.get("ok") is False for row in ledger))
        self.assertTrue(any("follow-up issue" in message.lower() for message in self.logs))

    def test_lost_issue_answer_is_confirmed_by_marker_without_a_second_create(self):
        self.lose_issue_answer = True

        self.run_followup()
        self.run_followup()

        self.assertEqual(len(self.issues), 1)
        self.assertIsNone(self.authority.read(self.resource).record.pending_effect)

    def test_uncertain_lost_issue_answer_does_not_leave_the_claim_pending(self):
        self.lose_issue_answer = True

        self.run_followup()

        self.assertEqual(len(self.issues), 1)
        self.assertIsNone(self.authority.read(self.resource).record.pending_effect)

    def test_lost_issue_reply_uses_one_of_three_followup_slots_across_retries(self):
        self.lose_issue_answer = True
        verdict = self.root / "verdict.md"
        bullets = [f"- P2 bin/pr-chain:{i} - finding {i} - input {i} - repro {i}" for i in range(4)]
        verdict.write_text("PASS\nFollow-up:\n" + "\n".join(bullets) + "\n", encoding="utf-8")

        with patch.object(pc, "bug_template", return_value=("", [])):
            pc.file_followups(1023, verdict)
            pc.file_followups(1023, verdict)

        self.assertEqual(len(self.issues), 3)

    def test_definite_issue_refusal_does_not_use_a_followup_slot(self):
        original, creates = self.github_run, [0]

        def refuse_first_issue(args, **kwargs):
            if list(args[:2]) == ["issue", "create"]:
                creates[0] += 1
                if creates[0] == 1:
                    return subprocess.CompletedProcess(
                        args, 1, "", "could not add label: 'priority/p2' not found"
                    )
            return original(args, **kwargs)

        verdict = self.root / "verdict.md"
        bullets = [f"- P2 bin/pr-chain:{i} - finding {i} - input {i} - repro {i}" for i in range(4)]
        verdict.write_text("PASS\nFollow-up:\n" + "\n".join(bullets) + "\n", encoding="utf-8")

        with (patch.object(pc.github, "run", side_effect=refuse_first_issue),
              patch.object(pc, "bug_template", return_value=("", []))):
            pc.file_followups(1023, verdict)

        self.assertEqual(creates[0], 4)
        self.assertEqual(len(self.issues), 3)
        self.assertIsNone(self.authority.read(self.resource).record.pending_effect)

    def test_lost_issue_reply_restart_does_not_create_a_duplicate(self):
        self.lose_issue_answer = True

        with (patch.object(pc, "current_shared_operation_scope", return_value="first-run"),
              patch.object(pc, "set_state", side_effect=OSError("simulated stop before state write")),
              self.assertRaises(OSError)):
            self.run_followup()

        self.assertEqual(len(self.issues), 1)
        self.assertIsNotNone(self.authority.read(self.resource).record.pending_effect)

        with patch.object(pc, "current_shared_operation_scope", return_value="restarted-run"):
            self.run_followup()

        self.assertEqual(len(self.issues), 1)

    def test_lost_issue_reply_after_stale_claim_takeover_does_not_duplicate(self):
        self.lose_issue_answer = True

        with (patch.object(pc, "set_state", side_effect=OSError("simulated stop before attempt save")),
              self.assertRaises(OSError)):
            self.run_followup()

        old = self.authority.read(self.resource)
        self.assertIsNotNone(old.record.pending_effect)
        self.assertTrue(reconcile_pending_command(self.authority, old))

        clock = [0.0]
        self.authority._monotonic = lambda: clock[0]
        observation = self.authority.observe_staleness(self.resource)
        clock[0] = observation.ready_at_monotonic
        new = self.authority.takeover(self.resource, observation, "host-b", "new-run")
        self.owner.snapshot = new
        self.owner.generation = new.record.generation
        self.owner.run_id = new.record.run_id
        self.owner.publisher = Publisher(self.authority, new)

        self.run_followup()

        self.assertEqual(len(self.issues), 1)

    def test_saved_attempt_clears_pending_effect_after_restart(self):
        self.lose_issue_answer = True
        original_finish = self.authority.finish_effect

        def stop_after_attempt(_snapshot, _operation_id, _result):
            raise OSError("simulated stop after saving the attempt")

        with (patch.object(pc, "current_shared_operation_scope", return_value="first-run"),
              patch.object(self.authority, "finish_effect", side_effect=stop_after_attempt),
              self.assertRaises(OSError)):
            self.run_followup()

        state_path = pc.state_path(1023)
        self.assertTrue(state_path.exists(), "attempt state must be saved before clearing the pending effect")
        state = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertTrue(state.get("followup_attempted"))
        self.assertIsNotNone(self.authority.read(self.resource).record.pending_effect)

        with (patch.object(self.authority, "finish_effect", side_effect=original_finish),
              patch.object(pc, "current_shared_operation_scope", return_value="restarted-run")):
            self.run_followup()

        self.assertEqual(len(self.issues), 1)
        self.assertIsNone(self.authority.read(self.resource).record.pending_effect)

    def test_distinct_operation_scopes_share_one_completed_followup_create(self):
        original_set_state = pc.set_state
        published, release_first = threading.Event(), threading.Event()
        errors = []
        timeout = 30

        def delayed_state(pr, **kw):
            if threading.current_thread().name == "first-followup" and "followups" in kw:
                published.set()
                if not release_first.wait(timeout):
                    raise TimeoutError("second follow-up call did not reach the publication window")
            return original_set_state(pr, **kw)

        def run_followup(scope):
            try:
                pc.set_shared_operation_scope(scope)
                self.run_followup()
            except Exception as exc:  # noqa: BLE001 -- surface thread failures in the test thread
                errors.append(exc)
            finally:
                pc.clear_shared_operation_scope()

        first = threading.Thread(target=run_followup, args=("first-run",), name="first-followup")
        second = threading.Thread(target=run_followup, args=("second-run",), name="second-followup")
        started = []
        try:
            with patch.object(pc, "set_state", side_effect=delayed_state):
                first.start()
                started.append(first)
                self.assertTrue(published.wait(timeout))
                second.start()
                started.append(second)
                second.join(timeout)
                release_first.set()
                first.join(timeout)
            self.assertFalse(first.is_alive() or second.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(len(self.issues), 1)
        finally:
            release_first.set()
            for thread in started:
                thread.join(timeout)

    def test_concurrent_lost_issue_reply_does_not_create_a_duplicate(self):
        first_created, second_waiting, first_done = threading.Event(), threading.Event(), threading.Event()
        original_run, original_sh = self.github_run, pc.sh
        errors = []
        timeout = 30

        def coordinated_run(args, **kwargs):
            result = original_run(args, **kwargs)
            if args[:2] == ["issue", "create"] and threading.current_thread().name == "first-followup":
                self.hide_issues_for_reads = 1
                first_created.set()
                if not second_waiting.wait(timeout):
                    raise TimeoutError("second follow-up call did not reach the publication window")
                raise ConnectionError("issue was created, but its answer was lost")
            return result

        def coordinated_sh(*args, **kwargs):
            if args[1:3] == ("issue", "create") and threading.current_thread().name == "second-followup":
                second_waiting.set()
                if not first_done.wait(timeout):
                    raise TimeoutError("first follow-up call did not finish its attempt")
            return original_sh(*args, **kwargs)

        def run_followup():
            try:
                self.run_followup()
            except Exception as exc:  # noqa: BLE001 -- surface thread failures in the test thread
                errors.append(exc)

        with (patch.object(pc.github, "run", side_effect=coordinated_run),
              patch.object(pc, "sh", side_effect=coordinated_sh)):
            first = threading.Thread(target=run_followup, name="first-followup")
            second = threading.Thread(target=run_followup, name="second-followup")
            first.start()
            self.assertTrue(first_created.wait(timeout))
            second.start()
            first.join(timeout)
            first_done.set()
            second.join(timeout)

        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(self.issues), 1)

    def test_nonzero_lost_reply_with_stale_marker_does_not_create_a_duplicate(self):
        original, lost = self.github_run, [True]

        def create_then_stale(args, **kwargs):
            result = original(args, **kwargs)
            if lost[0] and list(args[:2]) == ["issue", "create"] and result.returncode == 0:
                lost[0] = False
                self.hide_issues_for_reads = 1
                return subprocess.CompletedProcess(result.args, 1, "", "response lost after creation")
            return result

        with patch.object(pc.github, "run", create_then_stale):
            with patch.object(pc, "current_shared_operation_scope", return_value="first-run"):
                self.run_followup()
            with patch.object(pc, "current_shared_operation_scope", return_value="next-run"):
                self.run_followup()

        self.assertEqual(len(self.issues), 1)
        self.assertIsNone(self.authority.read(self.resource).record.pending_effect)

    def test_nonzero_issue_reply_after_create_is_confirmed_before_new_operation_scope(self):
        original = self.github_run

        def create_then_error(args, **kwargs):
            result = original(args, **kwargs)
            if list(args[:2]) == ["issue", "create"] and result.returncode == 0:
                return subprocess.CompletedProcess(result.args, 1, "", "response lost after issue creation")
            return result

        with patch.object(pc.github, "run", create_then_error):
            with patch.object(pc, "current_shared_operation_scope", return_value="first-run"):
                self.run_followup()
            with patch.object(pc, "current_shared_operation_scope", return_value="next-run"):
                self.run_followup()

        self.assertEqual(len(self.issues), 1)
        self.assertIsNone(self.authority.read(self.resource).record.pending_effect)


if __name__ == "__main__":
    raise SystemExit(unittest.main())
