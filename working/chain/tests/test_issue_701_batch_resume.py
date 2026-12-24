"""#701: a batch resume must select the BATCH-READY PR whose batch event started the chain."""
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue701_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class BatchResume(unittest.TestCase):
    def test_new_push_resumes_the_selected_pr_and_restarts_review_at_its_new_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            old_head, current_head = "a" * 40, "b" * 40
            saved = {"status": "BATCH-READY", "gate_head": old_head, "head": old_head, "reviewer": "saved approval"}
            lower = {"status": "AWAIT-HUMAN", "gate_head": "c" * 40, "head": "c" * 40}
            for number, state in ((12, lower), (20, saved)):
                path = work / "prs" / str(number) / "STATE.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(state))

            calls = []
            infos = {
                12: {"state": "OPEN", "headRefOid": lower["head"], "headRefName": "older-pr", "baseRefName": "main"},
                20: {"state": "OPEN", "headRefOid": current_head, "headRefName": "batch-pr", "baseRefName": "main"},
            }

            def run_chain(number, _args, **kwargs):
                context = kwargs.get("context") or {"requested_pr": number}
                choose_context = types.SimpleNamespace(
                    pc=pc,
                    pr=number,
                    external_entry=kwargs["entry"],
                    external_context=context,
                    shared=types.SimpleNamespace(),
                )
                selected = pc.chain_engine.shared_steps._choose(choose_context)
                route = None
                if selected["number"] == 20:
                    dispatch_context = types.SimpleNamespace(
                        pc=pc,
                        pr=selected["number"],
                        info=infos[selected["number"]],
                        counts={},
                        why="",
                        approved=kwargs.get("approved"),
                        external_entry=kwargs["entry"],
                        external_context=context,
                        shared=types.SimpleNamespace(
                            verified=True,
                            owner=types.SimpleNamespace(kind="pr"),
                            restored_state={},
                            resume_status=choose_context.shared.resume_status,
                        ),
                    )
                    route = pc.chain_engine.shared_steps.shared_resume_dispatch(dispatch_context, {})
                    calls.append((number, kwargs.get("approved"), context, selected["number"],
                                  choose_context.shared.resume_status, route, dispatch_context.head,
                                  dispatch_context.shared.resume_status))
                else:
                    calls.append((number, kwargs.get("approved"), context, selected["number"],
                                  choose_context.shared.resume_status, route, None, None))
                return "IDLE"

            with (
                patch.object(pc, "WORK", work),
                patch.object(pc, "BATCH", work / "batch.json"),
                patch.object(pc, "STOPFILE", work / "STOP"),
                patch.object(pc, "DRY", False),
                patch.object(pc, "SHARED_BATCH_VERIFIED", None),
                patch.object(pc, "_shared_batch_finish_claims"),
                patch.object(pc, "batch_plan"),
                patch.object(pc, "pr_info", side_effect=lambda number: infos[number]),
                patch.object(pc, "branch_head", side_effect=lambda info: info["headRefOid"]),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "approval_withdrawn", return_value=None),
                patch.object(pc, "run_chain", side_effect=run_chain),
                patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=[]),
                patch.object(pc, "log"),
            ):
                result = pc._batch_step_body(types.SimpleNamespace())

            self.assertEqual(result, [(20, "IDLE")])
            self.assertEqual(len(calls), 1)
            number, approved, context, selected, resume_state, route, head, dispatch_status = calls[0]
            self.assertEqual(number, 20)
            self.assertIsNone(approved)
            self.assertEqual(selected, 20)
            self.assertEqual(resume_state, saved)
            self.assertEqual(context["resume_candidates"], [(20, saved)])
            self.assertEqual((route, head, dispatch_status), ("new_pr", current_head, None))


if __name__ == "__main__":
    unittest.main()
