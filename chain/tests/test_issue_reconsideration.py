"""Issue retries require changed evidence and CI infrastructure diagnoses must be conclusive."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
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

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
_tmp = tempfile.TemporaryDirectory(prefix="issue-reconsider-")
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = _tmp.name
os.environ["PR_CHAIN_WT_ROOT"] = str(Path(_tmp.name) / "wt")
loader = importlib.machinery.SourceFileLoader("pc_reconsider", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class Reconsideration(unittest.TestCase):
    def test_retry_preserves_existing_local_branch_and_records_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            state = work / "issues/701/STATE.json"
            state.parent.mkdir(parents=True)
            state.write_text(json.dumps({
                "status": "BUILD-FAILED", "why": "builder said: BLOCKED cannot reproduce",
                "base": "a" * 40, "updated": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(1000)),
                "issue_fingerprint": "old",
            }))
            issue = {"number": 701, "title": "Example", "body": "Report", "state": "OPEN"}
            commands = []
            owner = SimpleNamespace(kind="issue", number=701, supervisor=None,
                                    snapshot=SimpleNamespace(record=SimpleNamespace(
                                        owned_branch_ref="refs/heads/fix/issue-701-example")))
            def sh(*args, **kwargs):
                commands.append(args)
                out = "b" * 40 if "rev-parse" in args else ""
                return subprocess.CompletedProcess(args, 1 if "show-ref" in args else 0, out, "")
            def make_wt(path, ref, branch=None):
                pass
            def agent(role, model, brief, wt, directory, key):
                (directory / "build-report.md").write_text("BLOCKED cannot reproduce")
                return {"rc": 0, "secs": 100}
            with (patch.multiple(pc, WORK=work, WT_ROOT=root / "wt", CHECKOUT=root / "checkout",
                                 STOPFILE=root / "STOP", NO_BUILD=root / "NO-BUILD", DRY=False, SHARED_OWNER=owner),
                  patch.object(pc, "sh", side_effect=sh),
                  patch.object(pc, "gh_json", side_effect=lambda *a: [] if a[:2] == ("pr", "list") else issue),
                  patch.object(pc, "release"),
                  patch.object(pc, "make_wt", side_effect=make_wt), patch.object(pc, "drop_wt"),
                  patch.object(pc, "preflight_issue", return_value="build"), patch.object(pc, "run_agent", side_effect=agent),
                  patch.object(pc, "ledger"),
                  patch.object(pc, "verify_issue_reproduction", return_value={
                      "result": "NOT REPRODUCED", "commit": "b" * 40,
                      "command": "pytest test_example.py", "runs": 20, "passed": 20,
                      "failed": 0, "output": "20 passed",
                  }) as verifier,
                  patch.object(pc, "post_issue_handoff_comment", return_value=True) as handoff):
                self.assertEqual(pc.build_issue(701, SimpleNamespace(build_model="stub")), "BUILD-FAILED")
            saved = json.loads(state.read_text())
            self.assertEqual(saved["reconsiderations"], 1)
            self.assertEqual(saved["verification"]["result"], "NOT REPRODUCED")
            self.assertTrue(saved["verification_handoff_published"])
            verifier.assert_called_once()
            handoff.assert_called_once()
            self.assertTrue(any(command[:3] == ("gh", "issue", "edit") and
                                "status/needs-repro" in command for command in commands))
            self.assertFalse(any("-D" in command for command in commands))
            closes = [c for c in commands if c[:3] == ("gh", "issue", "close")]
            self.assertEqual(len(closes), 1, "a cannot-reproduce build closes its issue")
            self.assertEqual(closes[0][3], "701")
            self.assertIn("not planned", closes[0])

    def test_close_comment_carries_what_the_builder_tried(self):
        report = ("## Checks run\nplaywright at 390px: holiday hats reachable\n\n## Not done\ntouch not tried\n\n"
                  "BLOCKED cannot reproduce")
        calls = []
        def sh(*args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")
        with patch.object(pc, "sh", side_effect=sh), patch.object(pc, "ledger"), patch.multiple(pc, DRY=False):
            pc.close_unreproduced(702, report)
        body = calls[0][calls[0].index("--comment") + 1]
        self.assertIn("playwright at 390px: holiday hats reachable", body)
        self.assertIn("touch not tried", body)
        self.assertIn("Reopen", body)

    def test_unreproduced_main_red_report_stays_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            (work / "issues/704").mkdir(parents=True)
            issue = {"number": 704, "title": "Main CI red", "state": "OPEN",
                     "body": "<!-- main-red:" + "c" * 40 + " -->\n\n## Main branch CI failure\n\nx"}
            commands = []
            owner = SimpleNamespace(kind="issue", number=704, supervisor=None,
                                    snapshot=SimpleNamespace(record=SimpleNamespace(
                                        owned_branch_ref="refs/heads/fix/issue-704-example")))
            def sh(*args, **kwargs):
                commands.append(args)
                out = "b" * 40 if "rev-parse" in args else ""
                return subprocess.CompletedProcess(args, 1 if "show-ref" in args else 0, out, "")
            def agent(role, model, brief, wt, directory, key):
                (directory / "build-report.md").write_text("BLOCKED cannot reproduce")
                return {"rc": 0, "secs": 100}
            with (patch.multiple(pc, WORK=work, WT_ROOT=root / "wt", CHECKOUT=root / "checkout",
                                 STOPFILE=root / "STOP", NO_BUILD=root / "NO-BUILD", DRY=False, SHARED_OWNER=owner),
                  patch.object(pc, "sh", side_effect=sh),
                  patch.object(pc, "gh_json", side_effect=lambda *a: [] if a[:2] == ("pr", "list") else issue),
                  patch.object(pc, "main_red_infra_reason", return_value=None),
                  patch.object(pc, "release"),
                  patch.object(pc, "make_wt"), patch.object(pc, "drop_wt"),
                  patch.object(pc, "preflight_issue", return_value="build"), patch.object(pc, "run_agent", side_effect=agent),
                  patch.object(pc, "ledger"), patch.object(pc, "post_issue_handoff_comment")):
                self.assertEqual(pc.build_issue(704, SimpleNamespace(build_model="stub")), "BUILD-FAILED")
            self.assertFalse([c for c in commands if c[:3] == ("gh", "issue", "close")])

    def test_other_build_failures_leave_the_issue_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            (work / "issues/703").mkdir(parents=True)
            issue = {"number": 703, "title": "Example", "body": "Report", "state": "OPEN"}
            commands = []
            owner = SimpleNamespace(kind="issue", number=703, supervisor=None,
                                    snapshot=SimpleNamespace(record=SimpleNamespace(
                                        owned_branch_ref="refs/heads/fix/issue-703-example")))
            def sh(*args, **kwargs):
                commands.append(args)
                out = "b" * 40 if "rev-parse" in args else ""
                return subprocess.CompletedProcess(args, 1 if "show-ref" in args else 0, out, "")
            def agent(role, model, brief, wt, directory, key):
                (directory / "build-report.md").write_text("BLOCKED needs a product decision")
                return {"rc": 0, "secs": 100}
            with (patch.multiple(pc, WORK=work, WT_ROOT=root / "wt", CHECKOUT=root / "checkout",
                                 STOPFILE=root / "STOP", NO_BUILD=root / "NO-BUILD", DRY=False, SHARED_OWNER=owner),
                  patch.object(pc, "sh", side_effect=sh),
                  patch.object(pc, "gh_json", side_effect=lambda *a: [] if a[:2] == ("pr", "list") else issue),
                  patch.object(pc, "release"),
                  patch.object(pc, "make_wt"), patch.object(pc, "drop_wt"),
                  patch.object(pc, "preflight_issue", return_value="build"), patch.object(pc, "run_agent", side_effect=agent),
                  patch.object(pc, "ledger"), patch.object(pc, "post_issue_handoff_comment")):
                self.assertEqual(pc.build_issue(703, SimpleNamespace(build_model="stub")), "BUILD-FAILED")
            self.assertFalse([c for c in commands if c[:3] == ("gh", "issue", "close")])

    def test_picker_checks_current_base_and_live_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "issues/701/STATE.json"
            state.parent.mkdir(parents=True)
            st = {"status": "BUILD-FAILED", "why": "builder said: BLOCKED cannot reproduce",
                  "base": "a" * 40, "updated": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - 1000))}
            state.write_text(json.dumps(st))
            ref = ["a" * 40]
            def git(*args, **kwargs):
                return SimpleNamespace(stdout=f"{ref[0]}\trefs/heads/{pc.CFG.branch}\n")
            with (patch.object(pc, "WORK", root),
                  patch.object(pc, "sh", side_effect=git), patch.object(pc, "gh_json", return_value={"title": "CI", "body": "report"}),
                  patch.object(pc, "main_red_infra_reason", return_value=None) as classify):
                self.assertIn("already tried", pc.local_issue_work(701))
                ref[0] = "b" * 40
                self.assertIn("already tried", pc.local_issue_work(701))
                classify.return_value = "main CI incomplete: current base passed"
                self.assertIsNone(pc.local_issue_work(701))
                state.write_text(json.dumps(dict(st, reconsiderations=2)))
                self.assertIn("already tried", pc.local_issue_work(701))

    def test_non_prefix_build_failure_retries_after_issue_edit(self):
        failure_at = int(time.time()) - 3600
        state = {
            "status": "BUILD-FAILED",
            "why": "push refused: remote rejected the branch",
            "base": "a" * 40,
            "updated": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(failure_at)),
            "issue_fingerprint": "before-edit",
        }
        issue = {"title": "Example", "body": "Updated after fixing the remote branch"}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_path = root / "issues/710/STATE.json"
            state_path.parent.mkdir(parents=True)
            state_path.write_text(json.dumps(state))

            def git(*args, **kwargs):
                return SimpleNamespace(stdout=f"{'a' * 40}\trefs/heads/{pc.CFG.branch}\n")

            with (patch.object(pc, "WORK", root), patch.object(pc, "CLAIMS", root / "claims"),
                  patch.object(pc, "build_history", return_value=[]),
                  patch.object(pc, "sh", side_effect=git), patch.object(pc, "gh_json", return_value=issue)):
                self.assertIsNone(pc.local_issue_work(710))

    def test_legacy_unreproduced_retries_after_issue_edit_only_under_cap(self):
        failure_at = 1000
        now = failure_at + 10 * 24 * 3600
        issue = {
            "title": "Example",
            "body": "Original report",
            "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(failure_at)),
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "issues/701/STATE.json"
            state.parent.mkdir(parents=True)
            state.write_text(json.dumps({
                "status": "BUILD-FAILED",
                "why": "builder said: BLOCKED cannot reproduce",
                "base": "a" * 40,
                "updated": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(failure_at)),
            }))

            def git(*args, **kwargs):
                return SimpleNamespace(stdout=f"{'a' * 40}\trefs/heads/{pc.CFG.branch}\n")

            def get_issue(*args, **kwargs):
                return issue

            with (patch.object(pc, "WORK", root), patch.object(pc, "CLAIMS", root / "claims"),
                  patch.object(pc.time, "time", return_value=now),
                  patch.object(pc, "sh", side_effect=git), patch.object(pc, "gh_json", side_effect=get_issue)):
                self.assertIn("already tried", pc.local_issue_work(701))
                issue["body"] = "Edited report"
                issue["updatedAt"] = time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime(failure_at + 2 * 24 * 3600)
                )
                self.assertIsNone(pc.local_issue_work(701))
                saved = json.loads(state.read_text())
                saved["reconsiderations"] = pc.ISSUE_RECONSIDER_CAP
                state.write_text(json.dumps(saved))
                self.assertIn("already tried", pc.local_issue_work(701))

    def test_legacy_unreproduced_policy_matches_runtime_on_issue_edit(self):
        failure_at = 1000
        st = {"status": "BUILD-FAILED", "why": "builder said: BLOCKED cannot reproduce", "base": "a" * 40,
              "updated": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(failure_at))}
        later = failure_at + 2 * 24 * 3600
        unedited = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(failure_at))
        edited = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(failure_at + 3600))
        self.assertTrue(pc.issue_retry_policy(st, later)["on_issue_edit"])
        self.assertEqual(pc.issue_retry_policy(st, later)["edit_scope"], "any_update")
        fingerprinted = dict(st, issue_fingerprint="stored")
        self.assertEqual(pc.issue_retry_policy(fingerprinted, later)["edit_scope"], "text")
        self.assertFalse(pc.issue_retry_allowed(st, "a" * 40, None, later, issue_updated_at=unedited))
        self.assertTrue(pc.issue_retry_allowed(st, "a" * 40, None, later, issue_updated_at=edited))
        capped = dict(st, reconsiderations=pc.ISSUE_RECONSIDER_CAP)
        self.assertFalse(pc.issue_retry_policy(capped, later)["on_issue_edit"])
        self.assertIsNone(pc.issue_retry_policy(capped, later)["edit_scope"])
        self.assertFalse(pc.issue_retry_allowed(capped, "a" * 40, None, later, issue_updated_at=edited))

    def test_unreadable_build_report_does_not_abort_idle_pick(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = {"status": "BUILD-FAILED", "why": "builder said: NO-REPORT",
                     "updated": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(1000))}
            path = root / "issues/702/STATE.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(state))
            (path.parent / "build-report.md").write_bytes(b"\xff\xfe not utf-8")
            history = [(702, {"secs": 30}, {"status": "BUILD-FAILED", "why": state["why"]})]
            with (patch.object(pc, "WORK", root), patch.object(pc, "CLAIMS", root / "claims"),
                  patch.object(pc, "build_history", return_value=history)):
                self.assertIn("already tried", pc.local_issue_work(702, history))
                self.assertFalse(pc.issue_retry_policy(state, 1060, issue=702)["auto_retry"])

    def test_changed_evidence_only_after_cooldown_and_under_cap(self):
        st = {"status": "BUILD-FAILED", "why": "builder said: BLOCKED cannot reproduce",
              "base": "a" * 40, "updated": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(1000))}
        self.assertFalse(pc.issue_retry_allowed(st, "a" * 40, None, 2000))
        self.assertFalse(pc.issue_retry_allowed(st, "b" * 40, None, 1001))
        self.assertFalse(pc.issue_retry_allowed(st, "b" * 40, None, 2000))
        self.assertTrue(pc.issue_retry_allowed(st, "b" * 40, None, 2000, base_relevant=True))
        self.assertFalse(pc.issue_retry_allowed(st, "b" * 40, None, 1000 + 25 * 3600, base_relevant=True))
        self.assertFalse(pc.issue_retry_allowed(dict(st, reconsiderations=2), "b" * 40, None, 2000))
        self.assertFalse(pc.issue_retry_allowed(dict(st, why="builder said: BLOCKED needs design"), "b" * 40, None, 2000))
        self.assertFalse(pc.issue_retry_allowed(dict(st, status="PR-OPENED"), "b" * 40, None, 2000))
        self.assertFalse(pc.issue_retry_allowed(dict(st, base=""), "b" * 40, None, 2000))
        st["issue_fingerprint"] = "old"
        self.assertTrue(pc.issue_retry_allowed(st, "a" * 40, "new", 2000))
        self.assertFalse(pc.issue_retry_allowed(st, "a" * 40, None, 2000))
        ci = dict(st, why="main CI incomplete: runner cancelled")
        self.assertFalse(pc.issue_retry_allowed(ci, "b" * 40, "old", 2000))
        self.assertTrue(pc.issue_retry_allowed(ci, "b" * 40, "new", 2000))

    def test_owner_and_labels_still_win(self):
        issue = {"number": 701, "labels": [{"name": "bug"}], "assignees": []}
        with patch.object(pc, "excluded_issues", return_value={}), patch.object(pc, "local_issue_work", return_value=None):
            self.assertIn("open PR", pc.issue_owner_reason(issue, {701: "open PR #8"}, ""))
            self.assertIn("assigned", pc.issue_owner_reason(dict(issue, assignees=[{"login": "owner"}]), {}, ""))
            self.assertIn("label", pc.issue_owner_reason(dict(issue, labels=[{"name": next(iter(pc.BLOCK_LABELS))}]), {}, ""))
            self.assertIn("remote branch", pc.issue_owner_reason(issue, {701: "remote branch exists"}, ""))

    def test_infra_only_requires_complete_matching_run(self):
        sha = "a" * 40
        body = (f"<!-- main-red:{sha} -->\n## Main branch CI failure\n\n"
                "Workflow run: https://github.com/example/repo/actions/runs/123\n\nFailed jobs:\n- ci/tests\n"
                "\nPull request: [#12](https://github.com/example/repo/pull/12)\n"
                f"\nTry reverting the merge with:\n\n`git revert -m 1 {sha}`")
        jobs = [
            {"name": "ci/tests", "conclusion": "failure", "steps": [
                {"name": "Fail unless every required test job passed", "conclusion": "failure"}]},
            {"name": "mac", "conclusion": "cancelled", "runner_id": 0, "runner_name": "", "steps": []},
            {"name": "tests", "conclusion": "success", "steps": []}]
        base = "c" * 40
        run = {"head_sha": sha, "head_branch": pc.CFG.branch, "status": "completed",
               "conclusion": "failure", "workflow_id": 42}
        current = {"id": 124, "head_sha": base, "head_branch": pc.CFG.branch, "event": "push",
                   "status": "completed", "conclusion": "success"}
        def api(*args):
            if "/workflows/" in args[1]:
                return {"workflow_runs": [current]}
            return {"jobs": jobs, "total_count": len(jobs)} if "/jobs" in args[1] else run
        with patch.object(pc, "REPO", "example/repo"), patch.object(pc, "gh_json", side_effect=api), patch.object(pc, "DRY", False):
            self.assertTrue(pc.main_red_infra_reason(body, base))
            self.assertIsNone(pc.main_red_infra_reason(body, "d" * 40))
            current["conclusion"] = "failure"
            self.assertIsNone(pc.main_red_infra_reason(body, base))
            current["conclusion"] = "success"
            self.assertIsNone(pc.main_red_infra_reason(body + "\nA test actually failed here.", base))
            jobs[-1]["conclusion"] = "failure"
            self.assertIsNone(pc.main_red_infra_reason(body, base))
            jobs[-1]["conclusion"] = "cancelled"
            jobs[-1]["runner_id"] = 9
            self.assertIsNone(pc.main_red_infra_reason(body, base))
            jobs[-1]["conclusion"] = "success"
            run["head_sha"] = "b" * 40
            self.assertIsNone(pc.main_red_infra_reason(body, base))
            self.assertIsNone(pc.main_red_infra_reason(body.replace("example/repo", "other/repo"), base))
            self.assertIsNone(pc.main_red_infra_reason("unmarked issue", base))


if __name__ == "__main__":
    unittest.main()
