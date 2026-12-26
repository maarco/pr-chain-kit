"""#831: a pull request that left the batch and waits in its `fix` queue for a resume pass is not claimed again by every
batch lap of the loop. The claim store and GitHub are stand-ins; the lap itself is the real code."""
import importlib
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
loader = importlib.machinery.SourceFileLoader("issue831_batch", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
shared_authority = importlib.import_module("shared_authority")


class BatchLap(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="issue831-")
        self.addCleanup(scratch.cleanup)
        self.work = Path(scratch.name)
        self.batch = self.work / "batch.json"

    def lap(self, *, head="new", approved="old", queued="new", seed=None, open_batch=False, run_chains=False):
        """One batch lap with #1. `head`: its branch now; `approved`: the audited head; `queued`: the head in the fix queue.
        Returns the numbers whose claims the lap took, the chains it started, and the fix queue afterwards."""
        path = self.work / "prs/1/STATE.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"status": "BATCH-READY", "head": approved, "gate_head": approved}))
        fix = [{"pr": 1, "head": queued, "seed": seed}] if queued else []
        self.batch.write_text(json.dumps({"pr": 900 if open_batch else None, "queue": [], "held": [], "fix": fix,
                                          **({"heads": {"1": approved}} if open_batch else {})}))
        info = {"number": 1, "state": "OPEN", "isDraft": False, "isCrossRepository": False, "headRefOid": head,
                "headRefName": "branch-1", "baseRefName": pc.CFG.branch, "author": {"login": "maarco"}, "labels": [], "reviewDecision": "APPROVED"}
        record = types.SimpleNamespace(lifecycle=shared_authority.ClaimLifecycle.WAITING, wake_condition="status:BATCH-READY",
                                       pending_effect=None, owned_branch_ref="refs/heads/branch-1", generation=1, run_id="run-1")
        authority = types.SimpleNamespace(read=lambda _resource: types.SimpleNamespace(record=record))
        taken, started = [], []
        with patch.multiple(
                pc, WORK=self.work, BATCH=self.batch, LEDGER=self.work / "ledger.jsonl", DRY=False, log=lambda _line: None,
                gh_client=lambda: types.SimpleNamespace(prs=lambda **_kw: [info]),
                pr_info=lambda _number: info, branch_head=lambda _info: head, pr_state=lambda _number: "OPEN", exclusion=lambda *_args: None,
                is_our_author=lambda _login: True,
                _shared_batch_authority=lambda: authority, _shared_batch_discover_open=lambda _authority: None,
                _shared_batch_latest_info=lambda _number: info,
                _shared_batch_manifest=lambda *_args: {"saved_state": {"gate_head": approved}},
                _shared_batch_activate=lambda _authority, members: taken.extend(m[0] for m in members),
                _shared_batch_finish_claims=lambda: None,
                batch_open_step=lambda b, *_rest, **_kw: (b, False), batch_plan=lambda *_args: None,
                run_chain=lambda number, *_args, **_kw: started.append(number) or "RESTING"):
            pc._shared_batch_step(types.SimpleNamespace(), run_chains=run_chains)
        return taken, started, json.loads(self.batch.read_text()).get("fix") or []

    def test_a_queued_pull_request_keeps_its_claim_free_and_its_place(self):
        for case, options in {"new push": {}, "red batch": {"head": "old", "queued": "old", "seed": "/tmp/batch-red-1.md"}}.items():
            with self.subTest(case=case):
                taken, started, queue = self.lap(**options)
                self.assertEqual((taken, started), ([], []))
                self.assertEqual([(f["pr"], f["head"], f["seed"]) for f in queue],
                                 [(1, options.get("queued", "new"), options.get("seed"))])

    def test_the_first_lap_after_a_push_queues_it(self):
        taken, _started, queue = self.lap(queued=None)
        self.assertEqual((taken, [(f["pr"], f["head"]) for f in queue]), ([1], [(1, "new")]))

    def test_a_newer_push_replaces_the_queued_head(self):
        taken, _started, queue = self.lap(head="newer")
        self.assertEqual((taken, [(f["pr"], f["head"]) for f in queue]), ([1], [(1, "newer")]))

    def test_a_member_of_the_open_batch_is_still_taken(self):
        self.assertEqual(self.lap(open_batch=True)[0], [1])

    def test_a_step_that_starts_the_chains_itself_still_takes_it(self):
        taken, started, _queue = self.lap(run_chains=True)
        self.assertEqual((taken, started), ([1], [1]))


if __name__ == "__main__":
    unittest.main()
