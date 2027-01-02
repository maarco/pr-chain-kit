"""#464 resume lane: `shared_resume_all` in pr mode for a BATCH-READY pull request (eligible, head moved, approval withdrawn,
approval restored), the batch-mode hand-off, the other land statuses, and one pull request's failure. GitHub is stubbed;
state lives in a scratch folder."""
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue464_resume", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

HEAD, OLD = "a" * 40, "b" * 40
GATE = {"status": "BATCH-READY", "gate_head": HEAD, "head": HEAD}


def pr(**kw):
    """One PR as pr_info reports it. isCrossRepository keeps branch_head off the network (it returns headRefOid)."""
    row = {"state": "OPEN", "isDraft": False, "isCrossRepository": True, "headRefOid": HEAD, "headRefName": "feature",
           "labels": [{"name": pc.HUMAN_LABEL}], "reviewDecision": "APPROVED"}
    row.update(kw)
    return row


def resume_pass(work, rows, remote=(), land_mode="pr", raises=(), dry=False):
    """One shared_resume_all pass. rows: {number: PR row}. remote: the (number, saved state) pairs the shared scan returns.
    raises: numbers whose chain run raises. Returns what the pass did."""
    chain, direct, batch, ledger = [], [], MagicMock(return_value=[]), MagicMock()

    def run_chain(number, _a, **kw):
        seen = json.loads(pc.state_path(number).read_text()).get("status")
        chain.append({"number": number, "approved": kw.get("approved"), "entry": kw.get("entry"), "status": seen,
                      "unapproved": bool((kw.get("context") or {}).get("batch_ready_unapproved"))})
        if number in raises:
            raise RuntimeError(f"#{number} broke while resuming")
        return "IDLE"

    def engine_run(_g, number, _a, **kw):
        direct.append({"number": number, "entry": kw.get("entry"), "context": kw.get("context")})
        return "IDLE"

    with patch.multiple(pc, WORK=work, STOPFILE=work / "STOP", DRY=dry, pr_info=lambda n, **_kw: rows[n],
                        chain_label=MagicMock(), ledger=ledger, log=MagicMock(), cleanup_pr=MagicMock(),
                        run_chain=run_chain, batch_step=batch), \
            patch.object(pc.CFG, "land_mode", land_mode), \
            patch.object(pc.chain_engine, "run", side_effect=engine_run), \
            patch.object(pc.chain_engine.shared_steps, "init"), \
            patch.object(pc.chain_engine.shared_steps, "remote_resume_candidates", return_value=list(remote)):
        results = pc.shared_resume_all(types.SimpleNamespace())
    needs_person = [c for c in ledger.call_args_list if c.kwargs.get("status") == "NEEDS-PERSON"]
    return {"results": results, "chain": chain, "direct": direct, "batch": batch.call_count, "needs_person_rows": len(needs_person)}


def dispatch_routes(work, rows, remote=(), land_mode="pr", dry=False):
    """One shared_resume_all pass whose chain runs go through the real shared_resume_dispatch. Returns one
    (route, approval handed over) pair per pull request the pass handed to the chain. A pull request with a shared
    claim gets that claim's state as its restored checkpoint, as a real resume does."""
    routes, steps, claims = [], pc.chain_engine.shared_steps, dict(remote)

    def dispatch(number, approved, context):
        restored = {"saved_state": claims[number], "counts": {}} if number in claims else {}
        ctx = types.SimpleNamespace(
            pc=pc, pr=number, info=None, why="", counts={}, approved=approved, external_entry="resume",
            external_context=dict(context or {}),
            shared=types.SimpleNamespace(verified=True, owner=types.SimpleNamespace(kind="pr"), restored_state=restored,
                                         gate_evidence={}))
        routes.append((steps.shared_resume_dispatch(ctx, {}), approved is not None))
        return "IDLE"

    with patch.multiple(pc, WORK=work, STOPFILE=work / "STOP", DRY=dry, pr_info=lambda n, **_kw: rows[n],
                        chain_label=MagicMock(), ledger=MagicMock(), log=MagicMock(), cleanup_pr=MagicMock(),
                        human_signal=lambda *_a, **_kw: ("none", None), batch_step=MagicMock(return_value=[]),
                        run_chain=lambda n, _a, **kw: dispatch(n, kw.get("approved"), kw.get("context"))), \
            patch.object(pc.CFG, "land_mode", land_mode), \
            patch.object(pc.chain_engine, "run", side_effect=lambda _g, n, _a, **kw: dispatch(n, None, kw.get("context"))), \
            patch.object(steps, "init"), \
            patch.object(steps, "remote_resume_candidates", return_value=list(remote)):
        pc.shared_resume_all(types.SimpleNamespace())
    return routes


class ResumeLane(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def seed(self, work, number, **state):
        path = work / "prs" / str(number) / "STATE.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state))
        return state

    def test_eligible_batch_ready_resumes_through_the_chain_with_its_approval(self):
        saved = self.seed(self.work, 412, **GATE)
        out = resume_pass(self.work, {412: pr()}, remote=[(412, saved)])
        self.assertEqual([(c["number"], c["entry"]) for c in out["chain"]], [(412, "resume")])
        self.assertEqual(out["chain"][0]["approved"]["gate_head"], HEAD)
        self.assertEqual(out["needs_person_rows"], 0)

    def test_post_approval_feedback_runs_again_through_the_human_gate(self):
        saved = self.seed(self.work, 412, **GATE)
        with patch.object(pc, "approval_withdrawn", return_value="a comment after the approval asks for changes"):
            out = resume_pass(self.work, {412: pr()}, remote=[(412, saved)])
        self.assertEqual([(c["number"], c["status"]) for c in out["chain"]], [(412, "AWAIT-HUMAN")])
        self.assertEqual(out["needs_person_rows"], 0)

    def test_local_save_without_a_shared_claim_resumes_without_its_approval(self):
        """A BATCH-READY save that exists only on this host (carried from an older release, or left by a lost claim) is
        not proof of approval. The chain runs without it and its dispatch is told so (#497); no file is rewritten, in a
        dry run or a live one, so nothing another process wrote meanwhile can be lost."""
        path = self.work / "prs" / "412" / "STATE.json"
        for dry in (False, True):
            with self.subTest(dry=dry):
                self.seed(self.work, 412, **GATE)
                before = path.read_text()
                out = resume_pass(self.work, {412: pr()}, remote=[], dry=dry)
                self.assertEqual([(c["number"], c["approved"], c["unapproved"]) for c in out["chain"]], [(412, None, True)])
                self.assertEqual(path.read_text(), before)

    def test_a_shared_batch_ready_claim_on_the_same_head_keeps_its_approval(self):
        saved = self.seed(self.work, 412, **GATE)
        out = resume_pass(self.work, {412: pr()}, remote=[(412, saved)])
        self.assertEqual([c["unapproved"] for c in out["chain"]], [False])

    def test_stale_local_batch_ready_takes_the_status_the_shared_claim_holds(self):
        """The shared scan says AWAIT-HUMAN, the local file still says BATCH-READY: the dispatch reads the local file, so it
        must hold the shared status before the resume runs (#497). Both land modes."""
        for land_mode in ("pr", "batch"):
            with self.subTest(land_mode=land_mode):
                self.seed(self.work, 412, **GATE)
                remote = {"status": "AWAIT-HUMAN", "gate_head": HEAD, "head": HEAD}
                out = resume_pass(self.work, {412: pr()}, remote=[(412, remote)], land_mode=land_mode)
                self.assertEqual(out["chain"], [])
                self.assertEqual([d["number"] for d in out["direct"]], [412])
                saved = json.loads((self.work / "prs" / "412" / "STATE.json").read_text())
                self.assertEqual(saved["status"], "AWAIT-HUMAN")

    def test_stale_local_batch_ready_that_cannot_be_replaced_stops_the_pass(self):
        self.seed(self.work, 412, **GATE)
        remote = {"status": "AWAIT-HUMAN", "gate_head": HEAD, "head": HEAD}
        with patch.object(pc, "write_json_atomic", side_effect=OSError("read-only work folder")), \
                self.assertRaises(RuntimeError):
            resume_pass(self.work, {412: pr()}, remote=[(412, remote)])

    def test_dry_run_neither_rewrites_nor_resumes_a_stale_local_batch_ready(self):
        """A dry run writes nothing, so it cannot replace the stale local file: the pull request is not handed on."""
        path = self.work / "prs" / "412" / "STATE.json"
        for land_mode in ("pr", "batch"):
            with self.subTest(land_mode=land_mode):
                self.seed(self.work, 412, **GATE)
                before = path.read_text()
                remote = [(412, {"status": "AWAIT-HUMAN", "head": HEAD})]
                out = resume_pass(self.work, {412: pr()}, remote=remote, land_mode=land_mode, dry=True)
                self.assertEqual((out["chain"], out["direct"]), ([], []))
                self.assertEqual(path.read_text(), before)

    def test_only_a_shared_claim_for_this_head_routes_a_batch_ready_file_to_landing(self):
        """#497, every combination: the local file says BATCH-READY at the current head (or is missing), crossed with what
        the shared claim holds, the land mode, a withdrawn approval and a dry run. The route comes from the real dispatch.
        Only a shared BATCH-READY claim for the current head, approval intact, reaches resume_land_try."""
        ready, old = dict(GATE), {**GATE, "gate_head": OLD, "head": OLD}
        waiting = {"status": "AWAIT-HUMAN", "gate_head": HEAD, "head": HEAD}
        land = [("resume_land_try", True)]
        review = [("new_pr", False)]
        table = [  # (land mode, local file, shared claim, PR row, live routes, dry routes)
            ("pr", ready, None, pr(), review, review),
            ("pr", ready, waiting, pr(), [("no_signal", False)], []),
            ("pr", ready, ready, pr(), land, land),
            ("pr", ready, old, pr(), review, review),
            ("pr", ready, ready, pr(isDraft=True), [], []),
            ("pr", ready, None, pr(isDraft=True), [], []),
            ("pr", None, ready, pr(), land, land),
            ("pr", None, old, pr(), review, review),
            ("batch", ready, None, pr(), [], []),
            ("batch", ready, waiting, pr(), [("no_signal", False)], []),
        ]
        path = self.work / "prs" / "412" / "STATE.json"
        for land_mode, local, claim, row, live, dry_routes in table:
            for dry, expected in ((False, live), (True, dry_routes)):
                with self.subTest(land_mode=land_mode, local=local and local["gate_head"][:1], dry=dry,
                                  claim=claim and (claim["status"], claim["gate_head"][:1]), draft=row["isDraft"]):
                    path.unlink(missing_ok=True)
                    if local:
                        self.seed(self.work, 412, **local)
                    remote = [(412, dict(claim))] if claim else []
                    before = path.read_text() if path.exists() else None
                    self.assertEqual(dispatch_routes(self.work, {412: row}, remote, land_mode, dry), expected)
                    if dry:  # a dry run writes nothing, a withdrawn approval included
                        self.assertEqual(path.read_text() if path.exists() else None, before)

    def test_batch_gate_state_writes_no_local_cache_in_a_dry_run(self):
        path = self.work / "prs" / "412" / "STATE.json"
        saved = {"saved_state": {"gate_head": HEAD, "head": HEAD}}
        for dry in (True, False):
            with self.subTest(dry=dry), \
                    patch.multiple(pc, WORK=self.work, DRY=dry, _shared_batch_manifest=lambda *_a: saved,
                                   is_our_author=lambda _login: True):
                path.unlink(missing_ok=True)
                state = pc._shared_batch_gate_state(None, None, None, 412, {"author": {"login": "author"}})
                self.assertEqual((state["status"], state["gate_head"]), ("BATCH-READY", HEAD))
                self.assertEqual(path.exists(), not dry)

    def test_dry_run_writes_nothing_for_a_restored_approval_or_a_merged_pull_request(self):
        """The two remaining writes of the resume pass (#497): the local NEEDS-PERSON that goes back to BATCH-READY when
        approval returns, and the end state of a pull request merged or closed outside the chain."""
        path = self.work / "prs" / "412" / "STATE.json"
        saved = self.seed(self.work, 412, **GATE)
        resume_pass(self.work, {412: pr(isDraft=True)}, remote=[(412, saved)])  # live: withdrawn, local NEEDS-PERSON
        before = path.read_text()
        resume_pass(self.work, {412: pr()}, remote=[(412, saved)], dry=True)  # approval is back
        self.assertEqual(path.read_text(), before)
        self.seed(self.work, 412, status="AWAIT-HUMAN", head=HEAD)
        before = path.read_text()
        out = resume_pass(self.work, {412: pr(state="MERGED")}, dry=True)
        self.assertEqual((out["results"], path.read_text()), ([(412, "MERGED")], before))

    def test_moved_head_resumes_without_the_old_approval(self):
        saved = self.seed(self.work, 412, **{**GATE, "gate_head": OLD, "head": OLD})
        out = resume_pass(self.work, {412: pr()}, remote=[(412, saved)])
        self.assertEqual([(c["number"], c["approved"]) for c in out["chain"]], [(412, None)])

    def test_shared_claim_for_an_old_head_voids_a_newer_local_batch_ready(self):
        """The shared claim approves an old head; the local file says BATCH-READY at the current head. The chain's dispatch
        reads the local file, so it is told the saved approval does not hold (#497)."""
        self.seed(self.work, 412, **GATE)
        claim = {**GATE, "gate_head": OLD, "head": OLD}
        out = resume_pass(self.work, {412: pr()}, remote=[(412, claim)])
        self.assertEqual([(c["approved"], c["unapproved"]) for c in out["chain"]], [(None, True)])

    def test_moved_head_draft_waits_for_person_before_chain(self):
        saved = self.seed(self.work, 412, **{**GATE, "gate_head": OLD, "head": OLD})
        out = resume_pass(self.work, {412: pr(isDraft=True)}, remote=[(412, saved)])
        self.assertEqual(out["chain"], [])
        self.assertEqual(out["needs_person_rows"], 1)
        state_path = self.work / "prs" / "412" / "STATE.json"
        self.assertEqual(json.loads(state_path.read_text())["status"], "NEEDS-PERSON")

    def test_malformed_local_cache_recovers_from_remote_batch_ready_state(self):
        path = self.work / "prs" / "412" / "STATE.json"
        path.parent.mkdir(parents=True)
        path.write_text("{broken json")
        saved = dict(GATE)
        out = resume_pass(self.work, {412: pr()}, remote=[(412, saved)])
        self.assertEqual([(c["number"], c["approved"]["gate_head"]) for c in out["chain"]], [(412, HEAD)])
        self.assertEqual(out["results"], [(412, "IDLE")])

    def test_each_withdrawn_approval_reason_ends_needs_person_without_a_chain_run(self):
        hold = min(pc.HOLD_LABELS | pc.BLOCK_LABELS)
        reasons = {
            "draft": (pr(isDraft=True), {}),
            "changes requested": (pr(reviewDecision="CHANGES_REQUESTED"), {}),
            "approval dismissed": (pr(reviewDecision="REVIEW_REQUIRED"), {}),
            "hold label": (pr(labels=[{"name": pc.HUMAN_LABEL}, {"name": hold}]), {}),
            "human label removed": (pr(labels=[]), {"gate_at": 1}),
        }
        for name, (row, extra) in reasons.items():
            with self.subTest(reason=name):
                work = self.work / name.replace(" ", "_")
                saved = self.seed(work, 412, **GATE, **extra)
                out = resume_pass(work, {412: row}, remote=[(412, saved)])
                self.assertEqual(out["chain"], [])
                self.assertEqual(out["needs_person_rows"], 1)
                self.assertEqual(json.loads((work / "prs" / "412" / "STATE.json").read_text())["status"], "NEEDS-PERSON")

    def test_repeated_withdrawn_pass_does_not_record_needs_person_again(self):
        # The shared claim stays BATCH-READY after the first pass, so every later pass sees the same withdrawn approval.
        saved = self.seed(self.work, 412, **GATE)
        rows, remote = {412: pr(isDraft=True)}, [(412, saved)]
        first = resume_pass(self.work, rows, remote=remote)
        second = resume_pass(self.work, rows, remote=remote)
        self.assertEqual((first["needs_person_rows"], second["needs_person_rows"]), (1, 0))

    def test_restored_approval_hands_the_chain_a_batch_ready_state(self):
        saved = self.seed(self.work, 412, **GATE)
        remote = [(412, saved)]
        resume_pass(self.work, {412: pr(isDraft=True)}, remote=remote)  # withdrawn: local status becomes NEEDS-PERSON
        out = resume_pass(self.work, {412: pr()}, remote=remote)  # approval is back on the same head
        self.assertEqual([c["status"] for c in out["chain"]], ["BATCH-READY"])

    def test_batch_mode_leaves_batch_ready_to_the_batch_step(self):
        self.seed(self.work, 412, **GATE)
        out = resume_pass(self.work, {412: pr()}, remote=(), land_mode="batch")
        self.assertEqual((out["chain"], out["direct"], out["batch"]), ([], [], 1))

    def test_other_land_statuses_keep_the_plain_resume_call(self):
        states = {401: "READY", 402: "LAND-STOPPED", 403: "WAITING-CI", 404: "AWAIT-HUMAN"}
        saved = {n: self.seed(self.work, n, status=status, head=HEAD) for n, status in states.items()}
        out = resume_pass(self.work, {n: pr() for n in states})
        self.assertEqual(sorted(c["number"] for c in out["direct"]), sorted(states))
        for call in out["direct"]:
            self.assertEqual(call["entry"], "resume")
            self.assertEqual(call["context"], {"resume_candidates": [(call["number"], saved[call["number"]])]})
        self.assertEqual(out["chain"], [])

    def test_one_pull_request_failure_does_not_stop_the_others(self):
        broken = self.seed(self.work, 412, **GATE)
        self.seed(self.work, 413, status="READY", head=HEAD)
        self.seed(self.work, 414, **GATE)
        out = resume_pass(self.work, {412: pr(), 413: pr(), 414: pr()}, remote=[(412, broken)], raises=(412,))
        self.assertEqual(sorted(out["results"]), [(412, "RECOVERY-RETRY"), (413, "IDLE"), (414, "IDLE")])


if __name__ == "__main__":
    unittest.main()
