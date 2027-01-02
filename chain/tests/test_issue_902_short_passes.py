"""#902: a resume pass leaves whole new reviews to the free threads and lands what is finished before it retries the rest."""
import fixture_config  # noqa: I001

import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
sys.path.insert(0, str(ROOT / "chain"))
loader = importlib.machinery.SourceFileLoader("short_passes", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

SEEN, NEW = "a" * 40, "b" * 40
SAVES = {
    11: {"status": "RECOVERY-RETRY", "head": SEEN},
    12: {"status": "AWAIT-HUMAN", "head": SEEN, "gate_head": SEEN},  # new commits came after the pictures
    13: {"status": "AWAIT-HUMAN", "head": SEEN, "gate_head": SEEN},
    14: {"status": "READY", "head": SEEN},
}


class ShortPasses(unittest.TestCase):
    def resume(self, *, threads, claims=(), malformed=(), unreadable=()):
        """One pass over the four pull requests; returns those it ran itself, in order, and every outcome."""
        ran = []
        with tempfile.TemporaryDirectory() as folder:
            files = []
            for number, state in SAVES.items():
                files.append(Path(folder) / "prs" / str(number) / "STATE.json")
                files[-1].parent.mkdir(parents=True)
                files[-1].write_text("[]" if number in malformed else json.dumps(state))
            def pr_info(number):
                if number in unreadable:
                    raise TimeoutError("GitHub timeout")
                return {
                    "state": "OPEN", "headRefName": "b", "headRefOid": NEW if number in (12, 15) else SEEN,
                }

            with (
                patch.object(pc, "WORK", Path(folder)), patch.object(pc, "STOPFILE", Path(folder) / "STOP"),
                patch.object(pc, "DRY", False), patch.object(pc, "pr_state_files", return_value=files),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "pr_info", side_effect=pr_info),
                patch.object(pc.chain_engine.shared_steps, "init"),
                patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=list(claims)),
                patch.object(pc, "resume_worker_limit", return_value=threads),
                patch.object(pc, "acquire_resume_worker_slot", return_value=types.SimpleNamespace(close=lambda: None)),
                patch.object(pc, "_run_workflow", side_effect=lambda number, *_a, **_k: ran.append(number) or "DONE"),
                patch.object(pc, "upgrade_waits", return_value=False), patch.object(pc, "log") as logged,
                patch("builtins.print"),
            ):
                results = pc.shared_resume_all(types.SimpleNamespace(count=None), workers=1)
        answer = ran, dict(results)
        return (*answer, logged.call_args_list) if malformed or unreadable else answer

    def test_a_new_commit_after_the_pictures_is_left_to_a_free_thread(self):
        ran, results = self.resume(threads=3)
        self.assertNotIn(12, ran)
        self.assertEqual(results[12], "new commit: free for the next thread")

    def test_the_same_goes_for_one_that_only_the_shared_state_knows(self):
        ran, results = self.resume(threads=3, claims=[(15, {"status": "AWAIT-HUMAN", "head": SEEN, "gate_head": SEEN})])
        self.assertNotIn(15, ran)
        self.assertEqual(results[15], "new commit: free for the next thread")

    def test_an_unreadable_head_keeps_await_human_out_of_the_resume_queue(self):
        ran, results, logged = self.resume(threads=3, unreadable={12})

        self.assertNotIn(12, ran, f"a head read timeout sent the PR into the resume run: {ran}")
        self.assertNotIn(12, results)
        self.assertTrue(
            any("#12 resume skipped" in call.args[0] and "current PR head could not be read" in call.args[0]
                for call in logged),
            logged,
        )

    def test_what_is_finished_lands_before_an_interrupted_run_is_retried(self):
        self.assertEqual(self.resume(threads=3)[0], [13, 14, 11])

    def test_with_one_thread_the_pass_runs_it_itself(self):
        self.assertEqual(self.resume(threads=1)[0], [12, 13, 14, 11])

    def test_free_thread_trusts_exact_head_settled_mark_during_selection(self):
        head = "a" * 40
        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder) / "STATE.json"
            saved.write_text(json.dumps({
                "status": "WAITING-CI", "ci_wait": "review", "head": head, "ci_settled": head,
            }))
            snapshot = types.SimpleNamespace(
                oid="o",
                record=types.SimpleNamespace(
                    lifecycle="waiting",
                    wake_condition="status:WAITING-CI",
                    pending_effect=None,
                    resource=types.SimpleNamespace(
                        kind=types.SimpleNamespace(value="pr"), number=81,
                    ),
                ),
            )
            row = {
                "number": 81, "headRefOid": head, "headRefName": "topic", "labels": [],
                "author": {"login": "owner"}, "baseRefName": "main", "isCrossRepository": False,
            }
            with (
                patch.object(pc, "STOPFILE", types.SimpleNamespace(exists=lambda: False)),
                patch.object(pc, "NO_BUILD", types.SimpleNamespace(exists=lambda: True)),
                patch.object(pc, "DRY", False),
                patch.object(pc, "state_path", return_value=saved),
                patch.object(pc, "is_our_author", return_value=True),
                patch.object(pc, "exclusion", return_value=None),
                patch.object(pc, "batch_pr_reason", return_value=None),
                patch.object(pc, "pr_info", return_value={"headRefOid": head}),
                patch.object(pc, "branch_head", side_effect=lambda info: info["headRefOid"]),
                patch.object(pc, "ci_pending", side_effect=TimeoutError("check API timeout")) as ci_pending,
                patch.object(pc, "log"),
                patch.object(pc, "CFG", types.SimpleNamespace(land_mode="pr")),
                patch.object(pc, "shared_validate_runner", None),
            ):
                ctx = types.SimpleNamespace(
                    pc=pc, shared=types.SimpleNamespace(), external_entry="auto", external_context={}, why="",
                )

                def route(context, _kind, _number):
                    context.shared.pr_snapshot = snapshot
                    return "ready"

                with patch.multiple(
                    pc.chain_engine.shared_steps,
                    _register_environment=lambda *_args: None,
                    _open_prs=lambda *_args: [row],
                    _open_issues=lambda *_args: [],
                    _settings=lambda *_args: {"priority_order": []},
                    _rank_open_prs=lambda *_args: None,
                    _route_candidate=route,
                    _read_candidate_claim=lambda *_args: ("ready", snapshot, None),
                    _targets_configured_base=lambda *_args: True,
                    _limit_park=lambda *_args: False,
                    _read_remote_checkpoint=lambda *_args: None,
                    claim_status_mismatch=lambda *_args: None,
                    _clear_checkpoint_mismatch_reason=lambda *_args: None,
                    _machine_park_wakes=lambda *_args: None,
                ):
                    outcome = pc.chain_engine.shared_steps.shared_select(ctx, None)

            self.assertEqual(
                outcome, "pr",
                f"saved settled PR was passed over after {ci_pending.call_count} check read(s); got {outcome!r}",
            )
            ci_pending.assert_not_called()

    def test_a_newer_shared_state_decides(self):
        ran, _ = self.resume(threads=3, claims=[(12, {"status": "LAND-STOPPED", "head": NEW})])
        self.assertIn(12, ran)

    def test_resume_logs_non_object_saved_state(self):
        _ran, _results, logged = self.resume(threads=3, malformed={12})

        self.assertTrue(
            any("#12 resume skipped: saved work is not an object" in call.args[0] for call in logged), logged
        )


if __name__ == "__main__":
    unittest.main()
