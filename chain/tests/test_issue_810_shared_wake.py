"""A pull request parked MODEL-LIMIT under a shared claim comes back by itself when the pause ends (#810).

While the model command is paused the claim stays parked at the same head. The end of the pause, a new head or a
start by number each wake it. No person and no label is involved."""
import importlib
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
retry = importlib.import_module("test_issue_547_shared_retries")

PAUSED_UNTIL = 1_900_000_000


class ModelLimitWake(unittest.TestCase):
    def setUp(self):
        retry.SharedRetryCapTest.setUp(self)
        self.paused = {"solo": PAUSED_UNTIL}
        self.pc.model_limit_until = lambda name: self.paused.get(name, 0)

    def _wake(self, *, requested=False):
        saved = {"status": "MODEL-LIMIT", "head": retry.OLD_HEAD, "limit_model": "solo"}
        return retry.SharedRetryCapTest._wake(self, "status:MODEL-LIMIT", saved, requested=requested)

    def _work_through_symlink(self):
        target = self.root / "actual-work"
        target.mkdir()
        work = self.root / "work-alias"
        work.symlink_to(target, target_is_directory=True)
        return work

    def test_stays_parked_while_the_command_is_paused(self):
        self.assertEqual(self._wake(), (False, False))

    def test_remote_park_reason_recovers_command_when_local_state_was_not_saved(self):
        self.ctx.shared.owner = SimpleNamespace(kind="pr")
        snapshot = retry.make_parked_snapshot(
            "status:MODEL-LIMIT", reason="model command solo is out of usage; check later"
        )
        selected = {"kind": "pr", "number": retry.PR, "requested": False}
        state = {"status": "MODEL-LIMIT", "head": retry.OLD_HEAD}

        self.assertFalse(retry.shared_steps._machine_park_wakes(self.ctx, selected, snapshot, state))

    def test_shared_checkpoint_keeps_model_name_while_paused(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(retry.json.dumps({
            "status": "MODEL-LIMIT", "head": retry.OLD_HEAD, "limit_model": "solo",
        }), encoding="utf-8")
        self.ctx.shared.owner = SimpleNamespace(kind="pr")
        saved = retry.shared_steps._safe_saved_state(self.ctx)
        snapshot = retry.make_parked_snapshot("status:MODEL-LIMIT")
        selected = {"kind": "pr", "number": retry.PR, "requested": False}
        self.assertFalse(retry.shared_steps._machine_park_wakes(self.ctx, selected, snapshot, saved))

    def test_wakes_by_itself_when_the_pause_ends(self):
        self.paused.clear()
        self.assertEqual(self._wake(), (True, True))

    def test_a_start_by_number_wakes_it_during_the_pause(self):
        self.assertEqual(self._wake(requested=True), (True, True))

    def test_a_new_head_wakes_it_during_the_pause(self):
        self.info["headRefOid"] = retry.NEW_HEAD
        self.assertEqual(self._wake(), (True, True))

    def test_resume_dispatch_restores_the_checkpointed_stage(self):
        work = self._work_through_symlink()
        review_dir = work / "prs" / str(retry.PR) / "r1-review"
        review_dir.mkdir(parents=True)
        verdict_path = review_dir / "verdict.md"
        verdict_path.write_text("FAIL\n")
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(retry.json.dumps({
            "status": "MODEL-LIMIT", "head": retry.OLD_HEAD, "limit_model": "solo",
        }), encoding="utf-8")
        self.pc.WORK = work
        self.pc.STOPFILE = self.root / "STOP"
        self.pc.UI_RE = re.compile("\\.tsx$")
        self.pc.classify_dependency_pr = lambda _info: None
        self.ctx.info = dict(self.info)
        self.ctx.a = SimpleNamespace(vision_ok=False)
        self.ctx.counts = {}
        self.ctx.external_entry = "resume"
        self.ctx.shared.verified = True
        self.ctx.shared.owner = SimpleNamespace(kind="pr", number=retry.PR)
        self.ctx.shared.restored_stage = "fix"
        self.ctx.shared.restored_state = {
            "node": "fix",
            "head": retry.OLD_HEAD,
            "counts": {"rounds": 1},
            "saved_state": {"status": "MODEL-LIMIT", "head": retry.OLD_HEAD, "limit_model": "solo"},
            "stage_context": {
                "verdict": "FAIL",
                "vp": {"path": "r1-review/verdict.md"},
                "src": "review",
            },
        }

        route = retry.shared_steps.shared_resume_dispatch(self.ctx, {})

        self.assertEqual(route, "model_limit_resume_fix")
        self.assertEqual(self.ctx.vp, verdict_path)
        self.assertEqual(self.ctx.counts["rounds"], 1)

    def test_model_limit_checkpoint_keeps_stage_context(self):
        work = self.root / "work"
        pr_dir = work / "prs" / str(retry.PR)
        review_dir = pr_dir / "r1-review"
        review_dir.mkdir(parents=True)
        verdict_path = review_dir / "verdict.md"
        verdict_path.write_text("FAIL\n")
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(retry.json.dumps({
            "status": "MODEL-LIMIT", "head": retry.OLD_HEAD, "limit_model": "solo",
        }), encoding="utf-8")
        ctx = SimpleNamespace(
            pc=SimpleNamespace(WORK=work, state_path=lambda _number: self.state_path),
            pr=retry.PR,
            node="fix",
            counts={"rounds": 1},
            head=retry.OLD_HEAD,
            first_head=retry.OLD_HEAD,
            vp=verdict_path,
            verdict="FAIL",
            src="review",
            end_status="MODEL-LIMIT",
            shared=SimpleNamespace(owner=SimpleNamespace(kind="pr", number=retry.PR), issue_number=None),
        )

        checkpoint = retry.shared_steps._checkpoint_workflow_state(ctx)

        self.assertEqual(checkpoint["node"], "fix")
        self.assertEqual(checkpoint["end_status"], "MODEL-LIMIT")
        self.assertEqual(checkpoint["stage_context"]["vp"], {"path": "r1-review/verdict.md"})
        self.assertEqual(checkpoint["stage_context"]["verdict"], "FAIL")

    def test_model_limit_finish_marks_checkpoint_status(self):
        ctx = SimpleNamespace(shared=SimpleNamespace(owner=None), why=None)

        status = retry.shared_steps.finish(ctx, "MODEL-LIMIT", {"means": "quota"})

        self.assertEqual(status, "MODEL-LIMIT")
        self.assertEqual(ctx.end_status, "MODEL-LIMIT")

    def test_resume_dispatch_uses_shared_park_when_local_status_was_not_saved(self):
        work = self._work_through_symlink()
        review_dir = work / "prs" / str(retry.PR) / "r1-review"
        review_dir.mkdir(parents=True)
        (review_dir / "verdict.md").write_text("FAIL\n")
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(retry.json.dumps({"status": "running", "head": retry.OLD_HEAD}),
                                   encoding="utf-8")
        self.pc.WORK = work
        self.pc.STOPFILE = self.root / "STOP"
        self.pc.UI_RE = re.compile("\\.tsx$")
        self.pc.classify_dependency_pr = lambda _info: None
        self.ctx.info = dict(self.info)
        self.ctx.a = SimpleNamespace(vision_ok=False)
        self.ctx.counts = {}
        self.ctx.external_entry = "resume"
        self.ctx.shared.verified = True
        self.ctx.shared.owner = SimpleNamespace(
            kind="pr", number=retry.PR,
            snapshot=retry.make_parked_snapshot(
                "status:MODEL-LIMIT", reason="model command solo is out of usage",
            ),
        )
        self.ctx.shared.restored_stage = "fix"
        self.ctx.shared.restored_state = {
            "node": "fix", "head": retry.OLD_HEAD,
            "counts": {"rounds": 1},
            "saved_state": {"status": "running", "head": retry.OLD_HEAD},
            "stage_context": {
                "verdict": "FAIL", "vp": {"path": "r1-review/verdict.md"}, "src": "review",
            },
        }

        route = retry.shared_steps.shared_resume_dispatch(self.ctx, {})

        self.assertEqual(route, "model_limit_resume_fix")
        self.assertEqual(self.ctx.vp, review_dir / "verdict.md")

    def test_resume_dispatch_uses_checkpoint_status_after_local_write_failure(self):
        work = self.root / "work"
        review_dir = work / "prs" / str(retry.PR) / "r1-review"
        review_dir.mkdir(parents=True)
        (review_dir / "verdict.md").write_text("FAIL\n")
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(retry.json.dumps({"status": "running", "head": retry.OLD_HEAD}),
                                   encoding="utf-8")
        self.pc.WORK = work
        self.pc.STOPFILE = self.root / "STOP"
        self.pc.UI_RE = re.compile("\\.tsx$")
        self.pc.classify_dependency_pr = lambda _info: None
        self.ctx.info = dict(self.info)
        self.ctx.a = SimpleNamespace(vision_ok=False)
        self.ctx.counts = {}
        self.ctx.external_entry = "resume"
        self.ctx.shared.verified = True
        self.ctx.shared.owner = SimpleNamespace(kind="pr", number=retry.PR, snapshot=SimpleNamespace(record=SimpleNamespace()))
        self.ctx.shared.restored_stage = "fix"
        self.ctx.shared.restored_state = {
            "node": "fix", "end_status": "MODEL-LIMIT", "head": retry.OLD_HEAD,
            "counts": {"rounds": 1},
            "saved_state": {"status": "running", "head": retry.OLD_HEAD},
            "stage_context": {
                "verdict": "FAIL", "vp": {"path": "r1-review/verdict.md"}, "src": "review",
            },
        }

        route = retry.shared_steps.shared_resume_dispatch(self.ctx, {})

        self.assertEqual(route, "model_limit_resume_fix")


if __name__ == "__main__":
    unittest.main()
