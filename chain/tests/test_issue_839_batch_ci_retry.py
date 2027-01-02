"""#839: a red batch reruns failed Actions jobs once before it is closed."""
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("prchain_839", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


class BatchCIRetry(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.work = Path(self.folder.name)
        self.batch_path = self.work / "batch.json"
        self.ledger_path = self.work / "ledger.jsonl"
        self.base = "a" * 40
        self.commit = "b" * 40
        self.heads = {1: "c" * 40, 2: "d" * 40}
        self.pr_state, self.reruns, self.closed, self.landed, self.logs = "OPEN", [], [], [], []
        self.checks = "FAILURE"
        self.runs = {991: {"id": 991, "status": "completed", "conclusion": "failure", "run_attempt": 1}}
        pc.WORK = self.work
        pc.BATCH = self.batch_path
        pc.LEDGER = self.ledger_path
        pc.CHECKOUT = self.work
        pc.CFG.land_mode = "batch"
        pc.CFG.branch = "main"
        pc.DRY = False
        pc.SHARED_BATCH_VERIFIED = None
        pc.SHARED_BATCH_QUEUED = frozenset()
        pc.SHARED_BATCH_REPLAN = False
        pc.log = self.logs.append
        pc._shared_batch_step = pc._batch_step_body
        pc.with_lock = lambda body, **_kwargs: body()
        pc.batch_close = lambda _batch, why: (self.closed.append(why), setattr(self, "pr_state", "CLOSED"), True)[-1]
        pc.batch_landed = lambda batch, _rows: (self.landed.append(batch["pr"]), pc.batch_clear(batch))
        pc._shared_batch_delete_branch = lambda *_args: None
        pc._shared_batch_finish_claims = lambda: None
        pc.merge_flow.verify = lambda *_args: []
        pc.pr_state = lambda _number: self.pr_state
        pc.pr_info = lambda number: {
            "number": number,
            "state": "OPEN",
            "headRefOid": self.heads[number],
            "headRefName": f"pr-{number}",
            "baseRefName": "main",
            "isDraft": False,
            "author": {"login": "owner"},
        }
        pc.branch_head = lambda info: info["headRefOid"]
        pc.exclusion = lambda *_args: None
        pc.held_label = lambda _info: False
        pc.approval_withdrawn = lambda *_args: None
        pc.land = lambda *_args, **_kwargs: "MERGED"
        pc.gh_json = self.gh_json
        pc.gh_client = lambda: SimpleNamespace(prs=lambda **_kwargs: [])
        pc.sh = self.sh
        pc.batch_save({
            "pr": 900,
            "branch": "merge-flow/batch-20261230-000000",
            "base": self.base,
            "commit": self.commit,
            "heads": {str(number): head for number, head in self.heads.items()},
            "queue": [],
            "held": [],
        })
        for number, head in self.heads.items():
            state_path = pc.state_path(number)
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps({"status": "BATCH-READY", "gate_head": head}))

    def gh_json(self, *args):
        if args[:2] == ("pr", "view"):
            number = int(args[2])
            if number == 900:
                return {
                    "state": self.pr_state,
                    "isDraft": False,
                    "headRefOid": self.commit,
                    "baseRefName": "main",
                    "statusCheckRollup": self.rollup(self.checks),
                }
            return {"statusCheckRollup": self.rollup("SUCCESS")}
        if args[:1] == ("api",):
            path = args[1]
            if "/jobs?" in path:
                return {"jobs": [], "total_count": 0}
            if "/actions/runs/" in path:
                return deepcopy(self.runs[int(path.rsplit("/", 1)[1])])
        raise AssertionError(f"unexpected GitHub read: {args!r}")

    def rollup(self, conclusion):
        return [{
            "name": name,
            "conclusion": conclusion,
            "detailsUrl": "https://github.com/example/repo/actions/runs/991/job/1",
        } for name in pc.kit.CHECKS]

    def sh(self, *args, **_kwargs):
        if args[:1] == ("git",):
            output = f"{self.base}\n" if "rev-parse" in args else ""
            return SimpleNamespace(returncode=0, stdout=output, stderr="")
        if args[:3] == ("gh", "run", "rerun"):
            self.reruns.append(args)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if args[:3] == ("gh", "run", "view"):
            return SimpleNamespace(returncode=0, stdout="FAIL chain/tests/test_shared_transport_cli.py\n", stderr="")
        raise AssertionError(f"unexpected command: {args!r}")

    def test_green_retry_lands_without_queueing_a_fixer(self):
        pc.batch_step(SimpleNamespace(cmd="batch-step"))

        self.assertEqual(self.pr_state, "OPEN")
        self.assertEqual(len(self.reruns), 1)
        self.assertEqual(self.closed, [])
        rows = [json.loads(line) for line in self.ledger_path.read_text().splitlines()]
        retry = next(row for row in rows if row.get("stage") == "batch-ci-rerun")
        self.assertIn("chain/tests/test_shared_transport_cli.py", retry["tests"])
        self.assertIn("chain/tests/test_shared_transport_cli.py", " ".join(self.logs))

        self.checks = "SUCCESS"
        self.runs[991].update(status="completed", conclusion="success", run_attempt=2)
        pc.batch_step(SimpleNamespace(cmd="batch-step"))

        self.assertEqual(self.landed, [900])
        self.assertEqual(self.closed, [])
        self.assertEqual(self.reruns, [self.reruns[0]])

    def test_second_red_splits_without_a_third_run(self):
        pc.batch_step(SimpleNamespace(cmd="batch-step"))
        self.assertEqual(self.pr_state, "OPEN")
        self.assertEqual(len(self.reruns), 1)

        self.runs[991].update(status="completed", conclusion="failure", run_attempt=2)
        pc.batch_step(SimpleNamespace(cmd="batch-step"))

        saved = json.loads(self.batch_path.read_text())
        self.assertEqual(self.pr_state, "CLOSED")
        self.assertEqual(len(self.reruns), 1)
        self.assertEqual(saved["queue"], [[1], [2]])
        self.assertIn("batch-split", [row.get("stage") for row in map(json.loads, self.ledger_path.read_text().splitlines())])

    def test_rejected_rerun_request_uses_the_existing_split_path(self):
        self.runs[992] = {"id": 992, "status": "completed", "conclusion": "failure", "run_attempt": 1}

        def split_rollup(conclusion):
            return [
                {"name": name, "conclusion": conclusion,
                 "detailsUrl": f"https://github.com/example/repo/actions/runs/{991 if i == 0 else 992}/job/1"}
                for i, name in enumerate(pc.kit.CHECKS)
            ]

        self.rollup = split_rollup
        original_sh = self.sh

        def reject_second_run(*args, **kwargs):
            if args[:3] == ("gh", "run", "rerun") and args[3] == "992":
                return SimpleNamespace(returncode=1, stdout="", stderr="denied")
            return original_sh(*args, **kwargs)

        pc.sh = reject_second_run
        pc.batch_step(SimpleNamespace(cmd="batch-step"))
        self.assertEqual(self.pr_state, "OPEN")
        self.assertEqual(len(self.reruns), 1)

        self.runs[991].update(status="completed", conclusion="success", run_attempt=2)
        pc.batch_step(SimpleNamespace(cmd="batch-step"))

        saved = json.loads(self.batch_path.read_text())
        self.assertEqual(self.pr_state, "CLOSED")
        self.assertEqual(saved["queue"], [[1], [2]])
        self.assertIn("batch-split", [row.get("stage") for row in map(json.loads, self.ledger_path.read_text().splitlines())])

    def test_partial_failed_run_lookup_uses_the_existing_split_path(self):
        self.runs[992] = {"id": 992, "status": "completed", "conclusion": "failure", "run_attempt": 1}

        def split_rollup(conclusion):
            return [
                {"name": name, "conclusion": conclusion,
                 "detailsUrl": f"https://github.com/example/repo/actions/runs/{991 if i == 0 else 992}/job/1"}
                for i, name in enumerate(pc.kit.CHECKS)
            ]

        self.rollup = split_rollup
        original_json = self.gh_json

        def lose_second_run(*args):
            if args[:1] == ("api",) and "/runs/992" in args[1]:
                raise RuntimeError("temporary Actions API failure")
            return original_json(*args)

        pc.gh_json = lose_second_run
        pc.batch_step(SimpleNamespace(cmd="batch-step"))

        saved = json.loads(self.batch_path.read_text())
        self.assertEqual(saved["ci_retry"]["runs"], {"991": 1})
        self.assertEqual(saved["ci_retry"]["unresolved"], ["992"])
        self.assertEqual(len(self.reruns), 1)

        self.runs[991].update(status="completed", conclusion="success", run_attempt=2)
        saved["ci_retry"]["requested_at"] = time.time() - 3600
        self.batch_path.write_text(json.dumps(saved))
        pc.batch_step(SimpleNamespace(cmd="batch-step"))

        saved = json.loads(self.batch_path.read_text())
        self.assertEqual(saved["queue"], [[1], [2]])
        self.assertEqual(len(self.reruns), 1)

    def test_interrupted_partial_rerun_uses_the_existing_split_path(self):
        self.runs[992] = {"id": 992, "status": "completed", "conclusion": "failure", "run_attempt": 1}

        def split_rollup(conclusion):
            return [
                {"name": name, "conclusion": conclusion,
                 "detailsUrl": f"https://github.com/example/repo/actions/runs/{991 if i == 0 else 992}/job/1"}
                for i, name in enumerate(pc.kit.CHECKS)
            ]

        self.rollup = split_rollup
        original_sh, calls = pc.sh, 0

        def stop_between_reruns(*args, **kwargs):
            nonlocal calls
            if args[:3] == ("gh", "run", "rerun"):
                calls += 1
                if calls == 2:
                    raise KeyboardInterrupt("process stopped between rerun requests")
            return original_sh(*args, **kwargs)

        pc.sh = stop_between_reruns
        try:
            pc.batch_step(SimpleNamespace(cmd="batch-step"))
        except KeyboardInterrupt:
            pass

        saved = json.loads(self.batch_path.read_text())
        self.assertEqual(set(saved["ci_retry"]["runs"]), {"991", "992"})
        self.assertEqual(len(self.reruns), 1)
        self.runs[991].update(status="completed", conclusion="success", run_attempt=2)
        saved["ci_retry"]["requested_at"] = time.time() - 3600
        self.batch_path.write_text(json.dumps(saved))
        pc.sh = original_sh
        pc.batch_step(SimpleNamespace(cmd="batch-step"))

        saved = json.loads(self.batch_path.read_text())
        self.assertEqual(saved["queue"], [[1], [2]])
        self.assertEqual(len(self.reruns), 1)


if __name__ == "__main__":
    raise SystemExit(__import__("pytest").main([__file__, "-q"]))
