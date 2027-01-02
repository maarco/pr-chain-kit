"""#922: a change request written after the approval keeps the pull request out of the landing."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue922_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

PR, HEAD = 922, "a" * 40
STATE = {"status": "BATCH-READY", "head": HEAD, "gate_head": HEAD, "gate_at": "2026-01-01T10:00:00Z"}
LABEL = [{"name": "human-approved"}]


class CommentAfterApproval(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.work = Path(scratch.name)
        (self.work / "prs" / str(PR)).mkdir(parents=True)
        (self.work / "prs" / str(PR) / "STATE.json").write_text(json.dumps(STATE))
        self.body, self.reads = "please move the button", 0
        self.info = {"number": PR, "state": "OPEN", "isDraft": False, "labels": LABEL, "headRefOid": HEAD,
                     "headRefName": "feature", "isCrossRepository": False, "files": [], "baseRefName": pc.CFG.branch, "reviewDecision": "APPROVED",
                     "updatedAt": "2026-01-01T12:00:00Z"}
        for name, value in (("WORK", self.work), ("BATCH", self.work / "batch.json"), ("DRY", False),
                            ("STOPFILE", self.work / "STOP"), ("LEDGER", self.work / "ledger.jsonl"),
                            ("TRUSTED", {"trusted"}), ("gh_events", self.events), ("branch_head", lambda info: info["headRefOid"])):
            self.patch(name, value)
        self.patch("gh_client", lambda: types.SimpleNamespace(pr=lambda _pr, max_age=15: self.info))
        self.patch("gh_json", lambda *_args, **_kwargs: {
            "updated_at": getattr(self, "latest_info", self.info)["updatedAt"],
            "labels": getattr(self, "latest_info", self.info)["labels"],
            "comments": getattr(self, "comment_count", 0),
        })

    def patch(self, name, value):
        patcher = patch.object(pc, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def events(self, path):
        self.reads += 1
        if path.endswith("/events"):
            return [{"event": "labeled", "label": LABEL[0], "actor": {"login": "trusted"}, "created_at": "2026-01-01T11:00:00Z"}]
        if path.endswith(f"issues/{PR}/comments"):
            return [{"user": {"login": "trusted"}, "created_at": "2026-01-01T11:30:00Z", "body": self.body}]
        return []

    def test_a_later_change_request_withdraws_the_approval(self):
        self.assertEqual(pc.approval_withdrawn(self.info, STATE), "a comment after the approval asks for changes")

    def test_dismissed_post_approval_feedback_is_not_replayed_from_cache(self):
        kind, payload = pc.comment_after_approval(PR, STATE)
        self.assertEqual(kind, "feedback")
        seed = pc.prepare_shared_human_seed(PR, STATE, payload)
        pc.dismiss_human_feedback(PR, seed)
        saved = json.loads(pc.state_path(PR).read_text())
        saved.update(
            status="AWAIT-HUMAN",
            why="trusted feedback after BATCH-READY: a comment after the approval asks for changes",
        )
        pc.state_path(PR).write_text(json.dumps(saved))
        self.assertIsNone(pc.human_signal(PR, saved)[0])
        ctx = types.SimpleNamespace(
            pc=pc, pr=PR, head=HEAD, why="", prev={}, counts={}, approved=None, info=self.info, external_entry="resume",
            external_context={}, shared=types.SimpleNamespace(
                verified=True, owner=types.SimpleNamespace(kind="pr"), resume_status=None,
                restored_state={"saved_state": saved}))
        self.assertEqual(pc.chain_engine.shared_steps.shared_resume_dispatch(ctx, {}), "unknown")

    def test_a_comment_that_says_approved_or_that_the_chain_wrote_changes_nothing(self):
        for body in ("approved", f"{pc.MARK}note -->\nstatus"):
            with self.subTest(body=body):
                self.body = body
                self.info["updatedAt"] += "x"
                self.assertIsNone(pc.approval_withdrawn(self.info, STATE))

    def test_comments_are_read_again_only_after_the_pull_request_changed(self):
        self.body = "approved"
        pc.approval_withdrawn(self.info, STATE)
        self.reads = 0
        self.assertIsNone(pc.approval_withdrawn(self.info, STATE))
        self.assertEqual(self.reads, 0)
        self.body, self.info["updatedAt"] = "please move the button", "2026-01-01T13:00:00Z"
        self.assertTrue(pc.approval_withdrawn(self.info, STATE))

    def test_a_new_comment_in_the_same_updated_at_second_invalidates_the_cache(self):
        self.body = "approved"
        self.comment_count = 0
        self.assertIsNone(pc.approval_withdrawn(self.info, STATE))
        self.body = "please move the button"
        self.comment_count = 1
        self.assertEqual(pc.approval_withdrawn(self.info, STATE), "a comment after the approval asks for changes")

    def test_feedback_payload_is_reused_until_updated_at_changes(self):
        first = pc.comment_after_approval(PR, STATE)
        self.reads = 0
        self.assertEqual(pc.comment_after_approval(PR, STATE), first)
        self.assertEqual(self.reads, 0)
        self.info["updatedAt"] = "2026-01-01T13:00:00Z"
        self.assertEqual(pc.comment_after_approval(PR, STATE)[0], "feedback")
        self.assertEqual(self.reads, 4)

    def test_a_stale_pr_projection_does_not_hide_a_new_comment(self):
        self.patch("gh_client", lambda: types.SimpleNamespace(pr=lambda _pr, max_age=15: self.latest_info))
        self.latest_info = dict(self.info)
        self.body = "approved"
        self.assertIsNone(pc.approval_withdrawn(self.info, STATE))
        self.latest_info["updatedAt"] = "2026-01-01T13:00:00Z"
        self.body = "please move the button"
        self.assertEqual(pc.approval_withdrawn(self.info, STATE), "a comment after the approval asks for changes")

    def test_issue_watermark_exposes_feedback_when_the_pr_projection_stays_stale(self):
        self.latest_info = dict(self.info)
        self.body = "approved"
        self.assertIsNone(pc.approval_withdrawn(self.info, STATE))
        self.latest_info["updatedAt"] = "2026-01-01T13:00:00Z"
        self.body = "please move the button"
        self.assertEqual(pc.approval_withdrawn(self.info, STATE), "a comment after the approval asks for changes")

    def test_human_signal_and_post_approval_route_share_one_cached_snapshot(self):
        first = pc.comment_after_approval(PR, STATE)
        self.reads = 0
        self.assertEqual(pc.human_signal(PR, STATE), first)
        self.assertEqual(self.reads, 0)

    def test_later_approval_clears_a_stale_review_withdrawal(self):
        self.info["reviewDecision"] = "CHANGES_REQUESTED"
        self.info["updatedAt"] = "2026-01-01T13:00:00Z"
        self.latest_info = dict(self.info)

        def events(path):
            if path.endswith("/events"):
                return [{"event": "labeled", "label": LABEL[0], "actor": {"login": "trusted"},
                         "created_at": "2026-01-01T12:00:00Z"}]
            if path.endswith(f"issues/{PR}/comments"):
                return [{"user": {"login": "trusted"}, "created_at": "2026-01-01T11:30:00Z",
                         "body": "please move the button"}]
            return []

        self.patch("gh_events", events)
        self.assertIsNone(pc.approval_withdrawn(self.info, STATE))

    def test_a_later_approval_supersedes_feedback_with_stale_cached_labels(self):
        stale = dict(self.info, labels=[])
        fresh = dict(self.info, updatedAt="2026-01-01T13:00:00Z")
        self.patch("gh_client", lambda: types.SimpleNamespace(
            pr=lambda _pr, max_age=15: fresh if max_age == 0 else stale
        ))

        def events(path):
            if path.endswith("/events"):
                return [{"event": "labeled", "label": LABEL[0], "actor": {"login": "trusted"},
                         "created_at": "2026-01-01T12:00:00Z"}]
            if path.endswith("issues/922/comments"):
                return [{"user": {"login": "trusted"}, "created_at": "2026-01-01T11:00:00Z",
                         "body": "please move the button"}]
            return []

        self.patch("gh_events", events)
        self.assertIsNone(pc.approval_withdrawn(stale, STATE))
        self.assertEqual(pc.comment_after_approval(PR, STATE), ("approved", "2026-01-01T12:00:00Z"))

    def test_resumed_landing_uses_fresh_approval_before_routing_old_feedback(self):
        stale = dict(self.info, labels=[])
        fresh = dict(self.info, updatedAt="2026-01-01T13:00:00Z")
        self.patch("gh_client", lambda: types.SimpleNamespace(
            pr=lambda _pr, max_age=15: fresh if max_age == 0 else stale
        ))

        def events(path):
            if path.endswith("/events"):
                return [{"event": "labeled", "label": LABEL[0], "actor": {"login": "trusted"},
                         "created_at": "2026-01-01T12:00:00Z"}]
            if path.endswith("issues/922/comments"):
                return [{"user": {"login": "trusted"}, "created_at": "2026-01-01T11:00:00Z",
                         "body": "please move the button"}]
            return []

        self.patch("gh_events", events)
        saved = {**STATE, "status": "LAND-STOPPED"}
        pc.state_path(PR).write_text(json.dumps(saved))
        ctx = types.SimpleNamespace(
            pc=pc, pr=PR, head=HEAD, why="", prev={}, counts={}, approved=None, info=stale, external_entry="resume",
            external_context={}, shared=types.SimpleNamespace(
                verified=True, owner=types.SimpleNamespace(kind="pr"), resume_status=None,
                restored_state={"saved_state": saved}))
        seeds = []
        with patch.object(
            pc, "prepare_shared_human_seed",
            lambda *_args: seeds.append(True) or str(self.work / "seed"), create=True,
        ):
            route = pc.chain_engine.shared_steps.shared_resume_dispatch(ctx, {})
        self.assertEqual((route, seeds), ("resume_land_try", []))

    def test_the_pull_request_is_not_planned_into_a_group(self):
        planned, ended, resumed = [], [], []
        self.patch("pr_info", lambda _n, **_kw: self.info)
        self.patch("exclusion", lambda *_a: None)
        self.patch("die", lambda n, status, why: ended.append((n, status)) or status)
        self.patch("batch_plan", lambda b, live, ready, *_a: planned.extend(set(ready) - _a[0]))
        self.patch("run_chain", lambda n, *_a, **_kw: resumed.append(n) or "AWAIT-HUMAN")
        self.patch("_shared_batch_finish_claims", lambda: None)
        pc._batch_step_body(types.SimpleNamespace())
        self.assertEqual((planned, ended, resumed), ([], [(PR, "AWAIT-HUMAN")], [PR]))

    def test_a_watermark_only_comment_cache_does_not_plan_feedback(self):
        mark = f"{STATE['gate_at']} {self.info['updatedAt']}"
        pc.state_path(PR).with_name("comments.quiet").write_text(mark)
        planned, ended, resumed = [], [], []
        self.patch("pr_info", lambda _n, **_kw: self.info)
        self.patch("exclusion", lambda *_a: None)
        self.patch("die", lambda n, status, why: ended.append((n, status)) or status)
        self.patch("batch_plan", lambda b, live, ready, *_a: planned.extend(set(ready) - _a[0]))
        self.patch("run_chain", lambda n, *_a, **_kw: resumed.append(n) or "AWAIT-HUMAN")
        self.patch("_shared_batch_finish_claims", lambda: None)

        pc._batch_step_body(types.SimpleNamespace())

        self.assertEqual((planned, ended, resumed), ([], [(PR, "AWAIT-HUMAN")], [PR]))

    def test_batch_ready_feedback_is_routed_when_approval_label_was_removed(self):
        self.info["labels"] = []
        planned, ended, resumed = [], [], []
        self.patch("pr_info", lambda _n, **_kw: self.info)
        self.patch("exclusion", lambda *_a: None)
        self.patch("die", lambda n, status, why: ended.append((n, status)) or status)
        self.patch("batch_plan", lambda b, live, ready, *_a: planned.extend(set(ready) - _a[0]))
        self.patch("run_chain", lambda n, *_a, **_kw: resumed.append(n) or "AWAIT-HUMAN")
        self.patch("_shared_batch_finish_claims", lambda: None)

        pc._batch_step_body(types.SimpleNamespace())

        self.assertEqual((planned, ended, resumed), ([], [(PR, "AWAIT-HUMAN")], [PR]))

    def test_review_decision_does_not_hide_post_approval_feedback(self):
        self.info["reviewDecision"] = "CHANGES_REQUESTED"
        self.assertEqual(pc.human_signal(PR, STATE)[0], "feedback")
        planned, ended, resumed = [], [], []
        self.patch("pr_info", lambda _n, **_kw: self.info)
        self.patch("exclusion", lambda *_a: None)
        self.patch("die", lambda n, status, why: ended.append((n, status)) or status)
        self.patch("batch_plan", lambda b, live, ready, *_a: planned.extend(set(ready) - _a[0]))
        self.patch("run_chain", lambda n, *_a, **_kw: resumed.append(n) or "AWAIT-HUMAN")
        self.patch("_shared_batch_finish_claims", lambda: None)

        pc._batch_step_body(types.SimpleNamespace())

        self.assertEqual((planned, ended, resumed), ([], [(PR, "AWAIT-HUMAN")], [PR]))

    def test_feedback_closes_an_open_group_as_changed(self):
        base, commit = "c" * 40, "b" * 40
        batch = {"pr": 900, "heads": {str(PR): HEAD}, "branch": "batch-900", "commit": commit, "base": base,
                 "opened": "2099-01-01T00:00:00Z"}
        pc.BATCH.write_text(json.dumps(batch))
        closed, resumed = [], []
        self.patch("batch_ready", lambda: {PR: STATE})
        self.patch("pr_info", lambda _pr: self.info)
        self.patch("pr_state", lambda _pr: "OPEN")
        self.patch("exclusion", lambda *_args: None)
        self.patch("gh_json", lambda *_args: {"state": "OPEN", "baseRefName": pc.CFG.branch, "headRefOid": commit})
        self.patch("sh", lambda *_args, **_kw: types.SimpleNamespace(stdout=base, returncode=0))
        self.patch("batch_close", lambda _batch, why: closed.append(why) or True)
        self.patch("batch_settle_red", lambda saved, _rows: dict(saved, pr=None))
        self.patch("batch_plan", lambda *_args: None)
        self.patch("run_chain", lambda n, *_args, **_kwargs: resumed.append(n) or "AWAIT-HUMAN")
        self.patch("_shared_batch_finish_claims", lambda: None)

        pc._batch_step_body(types.SimpleNamespace())

        self.assertEqual(len(closed), 1)
        self.assertIn("changed or left the batch", closed[0])
        self.assertEqual(resumed, [PR])

    def test_a_watermark_only_comment_cache_closes_an_open_group_as_changed(self):
        batch = {"pr": 900, "heads": {str(PR): HEAD}, "branch": "batch-900", "commit": "b" * 40,
                 "base": "c" * 40, "opened": "2099-01-01T00:00:00Z"}
        pc.BATCH.write_text(json.dumps(batch))
        mark = f"{STATE['gate_at']} {self.info['updatedAt']}"
        pc.state_path(PR).with_name("comments.quiet").write_text(mark)
        closed, resumed = [], []
        self.patch("batch_ready", lambda: {PR: STATE})
        self.patch("pr_info", lambda _pr: self.info)
        self.patch("pr_state", lambda _pr: "OPEN")
        self.patch("exclusion", lambda *_args: None)

        def gh_json(*args):
            if len(args) > 1 and str(args[1]).endswith(f"/issues/{PR}"):
                return {"updated_at": self.info["updatedAt"], "labels": self.info["labels"]}
            return {"state": "OPEN", "baseRefName": pc.CFG.branch, "headRefOid": "b" * 40}

        self.patch("gh_json", gh_json)
        self.patch("sh", lambda *_args, **_kw: types.SimpleNamespace(stdout="c" * 40, returncode=0))
        self.patch("batch_close", lambda _batch, why: closed.append(why) or True)
        self.patch("batch_settle_red", lambda saved, _rows: dict(saved, pr=None))
        self.patch("batch_plan", lambda *_args: None)
        self.patch("run_chain", lambda n, *_args, **_kwargs: resumed.append(n) or "AWAIT-HUMAN")
        self.patch("_shared_batch_finish_claims", lambda: None)

        pc._batch_step_body(types.SimpleNamespace())

        self.assertEqual(len(closed), 1)
        self.assertIn("changed or left the batch", closed[0])
        self.assertEqual(resumed, [PR])

    def test_await_human_resume_reuses_feedback_from_the_batch_check(self):
        self.assertEqual(pc.approval_withdrawn(self.info, STATE), "a comment after the approval asks for changes")
        saved = {
            **STATE,
            "status": "AWAIT-HUMAN",
            "why": "trusted feedback after BATCH-READY: a comment after the approval asks for changes; sending it through the human gate",
        }
        (self.work / "prs" / str(PR) / "STATE.json").write_text(json.dumps(saved))
        ctx = types.SimpleNamespace(
            pc=pc, pr=PR, head=HEAD, why="", prev={}, counts={}, approved=None, info=self.info, external_entry="resume",
            external_context={}, shared=types.SimpleNamespace(
                verified=True, owner=types.SimpleNamespace(kind="pr"), resume_status=None,
                restored_state={"saved_state": saved}))
        with patch.object(pc, "prepare_shared_human_seed", lambda *_args: str(self.work / "seed"), create=True):
            self.assertEqual(pc.chain_engine.shared_steps.shared_resume_dispatch(ctx, {}), "resume_seed_check")
        self.assertEqual(self.reads, 4)

    def test_a_landing_that_waited_routes_feedback_through_the_human_gate_path(self):
        for status in ("WAITING-CI", "LAND-STOPPED"):
            with self.subTest(status=status):
                saved = {**STATE, "status": status}
                (self.work / "prs" / str(PR) / "STATE.json").write_text(json.dumps(saved))
                ctx = types.SimpleNamespace(
                    pc=pc, pr=PR, head=HEAD, why="", prev={}, counts={}, approved=None, info=self.info, external_entry="resume",
                    external_context={}, shared=types.SimpleNamespace(
                        verified=True, owner=types.SimpleNamespace(kind="pr"), resume_status=None,
                        restored_state={"saved_state": saved}))
                seeds = []
                with patch.object(
                    pc, "prepare_shared_human_seed",
                    lambda *_args, calls=seeds: calls.append(True) or str(self.work / "seed"), create=True,
                ):
                    route = pc.chain_engine.shared_steps.shared_resume_dispatch(ctx, {})
                self.assertEqual((route, seeds), ("resume_seed_check", [True]))

    def test_a_waited_landing_reuses_quiet_comments_until_updated_at_changes(self):
        self.body = "approved"
        saved = {**STATE, "status": "LAND-STOPPED"}
        (self.work / "prs" / str(PR) / "STATE.json").write_text(json.dumps(saved))
        ctx = types.SimpleNamespace(
            pc=pc, pr=PR, head=HEAD, why="", prev={}, counts={}, approved=None, info=self.info, external_entry="resume",
            external_context={}, shared=types.SimpleNamespace(
                verified=True, owner=types.SimpleNamespace(kind="pr"), resume_status=None,
                restored_state={"saved_state": saved}))
        with patch.object(pc, "prepare_shared_human_seed", lambda *_args: str(self.work / "seed"), create=True):
            pc.chain_engine.shared_steps.shared_resume_dispatch(ctx, {})
            pc.chain_engine.shared_steps.shared_resume_dispatch(ctx, {})
            self.assertEqual(self.reads, 4)
            self.info["updatedAt"] = "2026-01-01T13:00:00Z"
            self.body = "please move the button"
            self.assertEqual(pc.chain_engine.shared_steps.shared_resume_dispatch(ctx, {}), "resume_seed_check")
        self.assertEqual(self.reads, 8)

    def test_unreadable_comments_leave_an_open_batch_untouched_for_the_step(self):
        batch = {"pr": 900, "heads": {str(PR): HEAD}, "branch": "batch-900", "commit": "b" * 40, "base": "c" * 40}
        original = json.dumps(batch)
        pc.BATCH.write_text(original)
        self.patch("pr_info", lambda _pr: self.info)
        self.patch("pr_state", lambda _pr: "OPEN")
        unreadable, open_steps, planned, ended, resumed = [], [], [], [], []

        def events(path):
            if path.endswith(f"issues/{PR}/comments"):
                unreadable.append(path)
                raise RuntimeError("comments unavailable")
            return self.events(path)

        self.patch("gh_events", events)
        self.patch("batch_open_step", lambda *args: open_steps.append(args[0]) or (args[0], False))
        self.patch("batch_plan", lambda *args: planned.append(args))
        self.patch("die", lambda *args: ended.append(args))
        self.patch("run_chain", lambda *args, **kwargs: resumed.append(args))
        self.patch("_shared_batch_finish_claims", lambda: None)

        rows = pc._batch_step_body(types.SimpleNamespace())

        self.assertEqual(len(unreadable), 1)
        self.assertEqual((rows, open_steps, planned, ended, resumed), ([], [], [], [], []))
        self.assertEqual(pc.BATCH.read_text(), original)


if __name__ == "__main__":
    unittest.main()
