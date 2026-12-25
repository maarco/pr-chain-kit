"""#640: a PR parked NEEDS-PERSON is picked again on a scheduled lap once a person releases it, and never otherwise.

Each test drives the real shared_select on an "auto" (scheduled) or "resume" entry through the real candidate gate and the
real claim wake, to a started run. Faked: the candidate list, the claim read, and GitHub (labels, issue timeline, PR rows).
No gh, no network.
"""
import fixture_config
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
from shared_authority import ClaimLifecycle, ResourceIdentity, ResourceKind

WORK = pathlib.Path(tempfile.mkdtemp(prefix="release640--"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", loader))
loader.exec_module(bd)
bd.WORK = WORK
pc = bd._chain_mod()
pc.LEDGER = WORK / "ledger.jsonl"
shared = pc.chain_engine.shared_steps
steps = pc.chain_engine.chain_steps
LABEL = pc.NEEDS_PERSON_LABEL
HEAD, NEW_HEAD = "a" * 40, "b" * 40
CAP_WHY = "total agent-run cap reached (24 of 24 across all runs and heads); repeated findings: none recorded"
PLATFORM_WHY = "CI failed only on an unsupported platform"
POLICY_WHY = "PR body declares a hold"
SELECTED = {"kind": "pr", "number": 7, "requested": False}
PARKED = time.time() - 3600  # the claim's wake time for every park here; events a test adds after it are newer


class FakeGitHub:
    def __init__(self):
        self.labels = {7: set()}
        self.events = []  # (event, epoch seconds) for chain/needs-person, oldest first, as the issue timeline shows them
        self.pr_error = None
        self.timeline_error = None

    def applied(self, at):
        self.labels[7].add(LABEL)
        self.events.append(("labeled", at))

    def removed(self, at):
        self.labels[7].discard(LABEL)
        self.events.append(("unlabeled", at))

    def write(self, args):  # the board's gh_write: label edits only
        n = int(args[2])
        if "--remove-label" in args and args[args.index("--remove-label") + 1] == LABEL and LABEL in self.labels[n]:
            self.removed(time.time())
        if "--add-label" in args and args[args.index("--add-label") + 1] == LABEL:
            self.applied(time.time())

    def pr_info(self, _number, fresh=False, **_kw):
        if self.pr_error:
            raise self.pr_error
        return self.row()

    def label_events(self, _number):
        if self.timeline_error:
            raise self.timeline_error
        return list(self.events)

    def row(self, head=HEAD):
        return {"number": 7, "state": "OPEN", "author": {"login": "sample"}, "baseRefName": pc.CFG.branch,
                "isCrossRepository": False, "headRefName": "feat/7", "headRefOid": head,
                "labels": [{"name": name} for name in sorted(self.labels[7])]}


def save_state(**fields):
    folder = WORK / "prs" / "7"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "STATE.json").write_text(json.dumps(fields))


def load_state():
    return json.loads((WORK / "prs" / "7" / "STATE.json").read_text())


def write_ledger(*rows):
    (WORK / "ledger.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def stamp(at):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(at))  # the ledger's own format


def agent_rows(count):
    return [{"pr": 7, "stage": "agent", "role": "fix"} for _ in range(count)]


def snapshot(condition, reason, wake=PARKED):
    record = SimpleNamespace(
        resource=ResourceIdentity(pc.REPO, ResourceKind.PR, 7),
        lifecycle=ClaimLifecycle.WAITING, generation="gen-1", environment_id="env-1",
        wake_condition=condition, park_reason=reason, wake_updated_at_utc_ms=int(wake * 1000),
        checkpoint_oid="cp-1", pending_effect=None, handoff_status=None, run_id="run-1",
    )
    return SimpleNamespace(record=record, oid="snap-1")


class ReleaseRestartTest(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(WORK / "prs", ignore_errors=True)
        (WORK / "ledger.jsonl").unlink(missing_ok=True)
        self.gh = FakeGitHub()
        self.claim = snapshot("status:NEEDS-PERSON", PLATFORM_WHY)
        self.ctx = self.ctx_for("auto")
        limits = dict(pc.LIM)
        self.addCleanup(pc.LIM.update, limits)
        pc.LIM["max_agent_runs_per_pr"] = 24
        for patch in (
            mock.patch.object(pc, "is_our_author", return_value=True),
            mock.patch.object(pc, "exclusion", return_value=None),
            mock.patch.object(pc, "batch_pr_reason", return_value=None),
            mock.patch.object(pc, "pr_info", side_effect=lambda n, fresh=False, **kw: self.gh.pr_info(n, fresh, **kw)),
            mock.patch.object(pc, "label_events", create=True, side_effect=lambda n: self.gh.label_events(n)),
            mock.patch.object(pc, "branch_head", side_effect=lambda info: info["headRefOid"]),
            mock.patch.object(pc, "chain_label"),
            mock.patch.object(shared, "_read_candidate_claim", side_effect=lambda ctx, kind, n: ("ready", self.claim, None)),
            mock.patch.object(shared, "_read_remote_checkpoint", return_value=None),
            mock.patch.object(shared, "_clear_checkpoint_mismatch_reason", return_value=None),
            mock.patch.object(bd, "gh_write", side_effect=lambda args: self.gh.write(args)),
            mock.patch.object(bd, "gh_save", return_value=None),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def ctx_for(self, entry):
        shared_ns = SimpleNamespace(config={}, workflow={}, selected=None, pr_snapshot=None, candidate_pr=None,
                                    issue=None, authority=None, external_context={})
        return SimpleNamespace(pc=pc, pr=7, node=None, external_entry=entry, external_context={}, shared=shared_ns,
                               a=SimpleNamespace(), info=None, first_head=None, st0={}, prev={}, why="")

    def select(self, entry, claim):
        """One real shared_select lap. Only the candidate list and the claim read are faked."""
        self.ctx = self.ctx_for(entry)

        def route(ctx, kind, number):
            ctx.shared.pr_snapshot = claim
            return "waiting"

        with mock.patch.object(shared, "_choose", return_value=dict(SELECTED)), \
                mock.patch.object(shared, "_route_candidate", side_effect=route), \
                mock.patch.object(shared, "_register_environment", return_value=None):
            return shared.shared_select(self.ctx, {})

    def pick_pr(self, head=HEAD):
        """Run the normal picker against one open PR and its saved workflow state."""
        ctx = self.ctx_for("auto")
        row = self.gh.row(head=head)
        with mock.patch.object(shared, "_open_prs", return_value=[row]), \
                mock.patch.object(shared, "_open_issues", return_value=[]), \
                mock.patch.object(shared, "_rank_open_prs"), \
                mock.patch.object(shared, "_first_available", side_effect=lambda _ctx, _kind, rows, **_kw: rows[0] if rows else None), \
                mock.patch.object(shared, "_eligible_issues", return_value=[]), \
                mock.patch.object(shared, "_handoff_retry_candidates", return_value=[]):
            return shared._choose(ctx)

    def pick_waiting_claim(self, status, reason, head):
        """Run the normal picker, including its shared-claim wake gate."""
        ctx = self.ctx_for("auto")
        row = self.gh.row(head=head)
        claim = snapshot(f"status:{status}", reason)
        with mock.patch.object(shared, "_open_prs", return_value=[row]), \
                mock.patch.object(shared, "_open_issues", return_value=[]), \
                mock.patch.object(shared, "_rank_open_prs"), \
                mock.patch.object(shared, "_eligible_issues", return_value=[]), \
                mock.patch.object(shared, "_handoff_retry_candidates", return_value=[]), \
                mock.patch.object(shared, "_read_candidate_claim", return_value=("ready", claim, None)), \
                mock.patch.object(pc, "pr_info", return_value=row):
            return shared._choose(ctx)

    def test_scheduled_lap_claims_and_starts_a_released_park(self):
        save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD)
        self.gh.applied(PARKED - 600)
        self.gh.removed(PARKED + 60)  # a person removed the label after the park
        self.assertEqual(self.select("auto", self.claim), "pr", "the scheduled lap picks the released park")
        self.assertEqual(steps.start_run(self.ctx, None), "ok")
        self.assertEqual(load_state()["status"], "running", "the scheduled lap started the run")

    def test_stale_remote_checkpoint_does_not_block_a_release(self):
        save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD)
        self.gh.applied(PARKED - 600)
        self.gh.removed(PARKED + 60)
        remote = SimpleNamespace(claim_snapshot=self.claim,
                                 manifest={"workflow_state": {"saved_state": {"status": "running", "head": HEAD}}})
        with mock.patch.object(shared, "_read_remote_checkpoint", return_value=remote):
            self.assertEqual(self.select("auto", self.claim), "pr", "the claim names the park; the stale checkpoint does not")

    def test_missing_unreadable_or_contradicted_data_is_never_a_release(self):
        self.gh.applied(PARKED - 600)
        self.gh.removed(PARKED + 60)
        cap = snapshot("status:NEEDS-PERSON", CAP_WHY)
        save_state(status="NEEDS-PERSON", why=CAP_WHY, head=HEAD)
        (WORK / "ledger.jsonl").unlink(missing_ok=True)
        self.assertEqual(self.select("auto", cap), "none", "cap park, no ledger")
        (WORK / "ledger.jsonl").write_text("")
        self.assertEqual(self.select("auto", cap), "none", "cap park, empty ledger")
        (WORK / "ledger.jsonl").write_text("not json\n")
        self.assertEqual(self.select("auto", cap), "none", "cap park, unreadable ledger")
        write_ledger(*agent_rows(24), {"pr": 7, "stage": pc.RUNS_GRANTED, "cap": 30})
        self.assertEqual(self.select("auto", cap), "pr", "cap park, readable ledger under the cap: released")

        save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD)
        with mock.patch.object(pc, "pr_info", side_effect=lambda n, fresh=False, **kw: dict(self.gh.row(), labels=None)):
            self.assertEqual(self.select("auto", self.claim), "none", "labels null on the fresh read")
        self.gh.pr_error = RuntimeError("GitHub unavailable")
        self.assertEqual(self.select("auto", self.claim), "none", "GitHub unreadable")
        self.gh.pr_error = None
        self.gh.labels[7] = {LABEL}  # the fresh read says the label is on
        stale = dict(self.gh.row(), labels=[])  # the list row says it is off
        self.assertFalse(shared._pr_is_candidate(self.ctx, stale), "stale list row, fresh read says label on")
        no_list = self.gh.row()
        del no_list["labels"]
        self.assertFalse(shared._pr_is_candidate(self.ctx, no_list), "no label list on the list row")
        self.gh.labels[7] = set()
        self.assertEqual(self.select("auto", self.claim), "pr", "label off on the fresh read: released")

    def test_legacy_park_without_a_record_follows_the_timeline(self):
        cases = (
            ("removed after the park", [("labeled", PARKED - 600), ("unlabeled", PARKED + 60)], "pr"),
            ("removed before the park, the chain's own removal", [("labeled", PARKED - 900), ("unlabeled", PARKED - 300)], "none"),
            ("never applied", [], "none"),
        )
        for name, events, want in cases:
            with self.subTest(name):
                self.gh = FakeGitHub()
                self.gh.events = list(events)
                save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD)
                self.assertEqual(self.select("auto", self.claim), want)
        self.gh = FakeGitHub()
        self.gh.timeline_error = RuntimeError("timeline unavailable")
        save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD)
        self.assertEqual(self.select("auto", self.claim), "none", "timeline unreadable")

    def test_a_released_park_that_stops_again_parks_again_and_does_not_release_itself(self):
        save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD)
        self.gh.applied(PARKED - 600)
        self.gh.removed(PARKED + 60)
        self.assertEqual(self.select("auto", self.claim), "pr")
        self.assertEqual(steps.start_run(self.ctx, None), "ok")
        save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD)  # the same stop again: a later park
        again = snapshot("status:NEEDS-PERSON", PLATFORM_WHY, wake=PARKED + 120)
        self.assertEqual(self.select("auto", again), "none", "no label after the removal: the new park is not released")
        self.gh.applied(PARKED + 150)
        self.assertEqual(self.select("auto", again), "none", "label back on: not released")

    def test_policy_hold_stays_parked_after_its_label_is_removed(self):
        save_state(status="POLICY-HOLD", why=POLICY_WHY, head=HEAD, chain_label=LABEL)
        self.gh.applied(PARKED - 600)
        self.gh.removed(PARKED + 60)
        held = snapshot("status:POLICY-HOLD", POLICY_WHY)
        self.assertEqual(self.select("auto", held), "none", "the scheduled lap does not restart it")
        self.assertNotEqual(self.select("resume", held), "pr", "resume does not restart it")
        self.assertFalse(shared._pr_is_candidate(self.ctx, self.gh.row()), "selection skips a POLICY-HOLD park")

    def test_policy_hold_restarts_after_a_new_push(self):
        save_state(status="POLICY-HOLD", why=POLICY_WHY, head=HEAD, chain_label=LABEL)
        self.assertIsNone(self.pick_pr(HEAD), "the saved head stays parked")
        selected = self.pick_pr(NEW_HEAD)
        self.assertIsNotNone(selected, "the picker releases the new head")
        self.assertEqual(selected["number"], 7, "the picker takes the new head without the needs-person label")

    def test_cap_park_restarts_after_allow_more_runs(self):
        save_state(status="NEEDS-PERSON", why=CAP_WHY, head=HEAD, retries={HEAD: 1}, rest_total=2)
        write_ledger(*agent_rows(24))
        self.gh.applied(PARKED - 600)
        cap = snapshot("status:NEEDS-PERSON", CAP_WHY)
        self.assertEqual(self.select("auto", cap), "none", "capped and labelled: not picked")
        status, body = bd.allow_runs(7, {"more": 6})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.gh.labels[7], set(), "the board removed the label")
        self.assertEqual(self.select("auto", cap), "pr", "after Allow More Runs the scheduled lap picks the PR")
        self.assertEqual(steps.start_run(self.ctx, None), "ok")
        self.assertEqual(load_state()["status"], "running", "the run started")
        self.ctx.prev = {"status": "NEEDS-PERSON", "why": CAP_WHY, "retries": {HEAD: 1}}
        self.ctx.first_head = HEAD
        steps.lift_or_release(self.ctx, None)
        self.assertEqual(load_state().get("retries"), {}, "per-run counters start over")

    def test_cap_park_needs_a_grant_and_the_label_off(self):
        save_state(status="NEEDS-PERSON", why=CAP_WHY, head=HEAD)
        write_ledger(*agent_rows(24))
        self.gh.applied(PARKED - 600)
        self.gh.removed(PARKED + 60)
        cap = snapshot("status:NEEDS-PERSON", CAP_WHY)
        self.assertEqual(self.select("auto", cap), "none", "no grant: the count is at the cap")
        write_ledger(*agent_rows(24), {"pr": 7, "stage": pc.RUNS_GRANTED, "cap": 30})
        self.gh.applied(PARKED + 100)
        self.assertEqual(self.select("auto", cap), "none", "a grant with the label on: not picked")
        self.gh.removed(PARKED + 200)
        self.assertEqual(self.select("auto", cap), "pr", "a grant and the label off: picked")

    def test_cap_park_restarts_under_a_higher_configured_limit(self):
        save_state(status="NEEDS-PERSON", why=CAP_WHY, head=HEAD)
        write_ledger(*agent_rows(24))
        self.gh.applied(PARKED - 600)
        self.gh.removed(PARKED + 60)
        pc.LIM["max_agent_runs_per_pr"] = 30
        self.assertEqual(self.select("auto", snapshot("status:NEEDS-PERSON", CAP_WHY)), "pr", "24 runs under a limit of 30")

    def test_label_park_restarts_when_a_person_removes_the_label(self):
        save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD, chain_label=LABEL)
        self.gh.applied(PARKED - 600)
        self.assertEqual(self.select("auto", self.claim), "none", "label on: not picked")
        self.gh.removed(PARKED + 60)
        self.assertEqual(self.select("auto", self.claim), "pr", "label removed: picked")
        self.assertEqual(self.select("resume", self.claim), "pr", "label removed: resume picks it too")

    def test_reset_retries_restarts_the_capped_head(self):
        self.assertIn("CI-RED", pc.RETRYABLE)
        save_state(status="CI-RED", why="required checks red", head=HEAD, chain_label=LABEL, retries={HEAD: pc.RETRY_CAP})
        self.gh.labels[7] = {LABEL}
        status, body = bd.reset_retries(7, {"head": HEAD})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.gh.labels[7], set())
        self.assertEqual(self.select("auto", snapshot("status:CI-RED", "required checks red")), "pr",
                         "after Reset Retries the scheduled lap picks the PR")

    def released_claims(self):
        """What a finished run leaves behind: NEEDS-PERSON is a stopped end, so its claim is released, or was never written."""
        done = snapshot("status:NEEDS-PERSON", PLATFORM_WHY)
        done.record.lifecycle = ClaimLifecycle.RELEASED
        done.record.wake_condition = done.record.park_reason = done.record.wake_updated_at_utc_ms = None
        shared_end = {"pr": 7, "stage": "shared-end", "status": "NEEDS-PERSON", "ts": stamp(PARKED), "generation": "gen-1"}
        old_end = {"pr": 7, "stage": "end", "status": "NEEDS-PERSON", "ts": stamp(PARKED)}  # from before shared claims
        return (("claim released", done, shared_end), ("no claim", None, old_end))

    def test_a_park_whose_claim_is_released_restarts_from_the_ledger(self):
        for name, self.claim, end in self.released_claims():
            with self.subTest(name):
                self.gh = FakeGitHub()
                save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD)
                write_ledger(dict(end, why=PLATFORM_WHY))
                self.gh.applied(PARKED + 5)
                self.assertFalse(shared._pr_is_candidate(self.ctx, self.gh.row()), "label on")
                self.gh.removed(PARKED + 60)
                self.assertTrue(shared._pr_is_candidate(self.ctx, self.gh.row()), "label removed after the park")
                write_ledger(dict(end, why=PLATFORM_WHY, ts=stamp(PARKED + 120)))
                self.assertFalse(shared._pr_is_candidate(self.ctx, self.gh.row()), "it stopped again: a new park")

    def test_capacity_full_claim_preserves_the_older_released_park(self):
        save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD)
        self.gh.applied(PARKED - 600)
        capacity_full = snapshot("status:NEEDS-PERSON", PLATFORM_WHY)
        capacity_full.record.lifecycle = ClaimLifecycle.RELEASED
        capacity_full.record.generation = "gen-2"
        capacity_full.record.stage = "capacity-full"
        self.claim = capacity_full
        write_ledger({
            "pr": 7, "stage": "shared-end", "status": "NEEDS-PERSON", "ts": stamp(PARKED),
            "generation": "gen-1", "why": PLATFORM_WHY,
        })

        self.assertIsNone(self.pick_pr(), "capacity-full does not release the still-labelled park")
        self.assertIsNone(self.pick_pr(), "a second pass still leaves the label-held park alone")
        self.gh.removed(PARKED + 60)
        selected = self.pick_pr()
        self.assertEqual((selected["kind"], selected["number"]), ("pr", 7),
                         "a no-work capacity claim leaves the earlier human release intact")

    def test_pick_explains_a_needs_person_park_that_still_has_its_label(self):
        save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD)
        self.gh.applied(PARKED - 60)
        row = self.gh.row()
        row.update(additions=1, deletions=1, files=[])
        with mock.patch.object(shared, "_open_prs", return_value=[row]), \
                mock.patch.object(shared, "_open_issues", return_value=[]), \
                mock.patch.object(shared, "_rank_open_prs"), \
                mock.patch.object(shared, "_settings", return_value={"priority_order": []}), \
                mock.patch.object(shared, "init"), \
                mock.patch.object(pc, "UI_RE", mock.Mock(search=mock.Mock(return_value=None))):
            picked = shared.preview_prs(pc)

        self.assertEqual(picked[0]["owner"], "chain/needs-person label is still applied")

    def test_a_cap_park_whose_claim_is_released_needs_a_grant(self):
        save_state(status="NEEDS-PERSON", why=CAP_WHY, head=HEAD)
        self.gh.applied(PARKED + 5)
        self.gh.removed(PARKED + 60)
        for name, self.claim, end in self.released_claims():
            with self.subTest(name):
                write_ledger(*agent_rows(24), dict(end, why=CAP_WHY))
                self.assertFalse(shared._pr_is_candidate(self.ctx, self.gh.row()), "at the cap")
                write_ledger(*agent_rows(24), dict(end, why=CAP_WHY), {"pr": 7, "stage": pc.RUNS_GRANTED, "cap": 30})
                self.assertTrue(shared._pr_is_candidate(self.ctx, self.gh.row()), "Allow More Runs left room")

    def test_one_removal_never_starts_a_pr_another_host_has_run_since(self):
        """This host still has its old park, but the shared claim says another run came later."""
        save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD)
        self.gh.applied(PARKED + 5)
        self.gh.removed(PARKED + 60)
        (_, released, shared_end), (_, _none, old_end) = self.released_claims()
        released.record.generation = "gen-2"  # the other host's later run
        for name, self.claim, row in (("later claim, shared park", released, shared_end),
                                      ("later claim, park from before shared claims", released, old_end),
                                      ("claim gone, shared park", None, shared_end)):
            with self.subTest(name):
                write_ledger(dict(row, why=PLATFORM_WHY))
                self.assertFalse(shared._pr_is_candidate(self.ctx, self.gh.row()))

    def test_a_released_claim_without_its_own_park_in_the_ledger_stays_parked(self):
        save_state(status="NEEDS-PERSON", why=PLATFORM_WHY, head=HEAD)
        self.gh.applied(PARKED + 5)
        self.gh.removed(PARKED + 60)
        for name, self.claim, end in self.released_claims():
            park = dict(end, why=PLATFORM_WHY)
            cases = {"another PR's park": [dict(park, pr=8)], "a later end of another kind": [park, dict(park, status="ERROR")],
                     "no time": [dict(park, ts=None)], "empty": []}
            for case, rows in cases.items():
                with self.subTest(claim=name, ledger=case):
                    write_ledger(*rows)
                    self.assertFalse(shared._pr_is_candidate(self.ctx, self.gh.row()))
            (WORK / "ledger.jsonl").unlink()
            self.assertFalse(shared._pr_is_candidate(self.ctx, self.gh.row()), "no ledger")

    def test_stuck_restarts_after_a_new_push(self):
        save_state(status="STUCK", why="same area failed", head=HEAD, chain_label="", stuck_head=HEAD)
        self.assertIsNone(self.pick_pr(HEAD), "the saved head stays parked")
        selected = self.pick_pr(NEW_HEAD)
        self.assertIsNotNone(selected, "the picker releases the new head")
        self.assertEqual(selected["number"], 7, "the picker takes the new head")

    def test_waiting_policy_and_stuck_claims_release_after_a_new_push(self):
        for status, reason in (("POLICY-HOLD", POLICY_WHY), ("STUCK", "same area failed")):
            with self.subTest(status=status):
                save_state(status=status, why=reason, head=HEAD, stuck_head=HEAD)
                self.assertIsNone(
                    self.pick_waiting_claim(status, reason, HEAD),
                    "the shared claim keeps the saved head parked",
                )
                selected = self.pick_waiting_claim(status, reason, NEW_HEAD)
                self.assertIsNotNone(selected, "the normal picker releases the new head")
                self.assertEqual(selected["number"], 7)

    def test_allow_more_runs_does_not_promise_the_next_lap(self):
        save_state(status="NEEDS-PERSON", why=CAP_WHY, head=HEAD)
        write_ledger(*agent_rows(24))
        self.gh.applied(PARKED - 600)
        status, body = bd.allow_runs(7, {"more": 6})
        self.assertEqual(status, 200, body)
        self.assertIn("next scheduled lap", body["saved"])
        self.assertNotIn("running loop", body["saved"])


if __name__ == "__main__":
    unittest.main()
