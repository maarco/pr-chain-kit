"""#728: every change of a chain place writes one plain line, so a stuck chain explains itself."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))

shared_steps = importlib.import_module("shared_steps")
shared_authority = importlib.import_module("shared_authority")
ClaimLifecycle, ResourceIdentity, ResourceKind = (
    shared_authority.ClaimLifecycle,
    shared_authority.ResourceIdentity,
    shared_authority.ResourceKind,
)

NS = types.SimpleNamespace


def load_pc_module():
    """Load the CLI only when the resume tests run, after other tests configure their own work folder."""
    with patch.dict("os.environ", {"PR_CHAIN_CONFIG": fixture_config.path()}):
        loader = importlib.machinery.SourceFileLoader("issue728_chain", str(ROOT / "bin/pr-chain"))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(module)
        return module


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.logs = []

    def pc(self, **extra):
        values = {"WORK": self.work, "DRY": False, "LIM": {"prs_at_once": 2}, "log": self.logs.append,
                  "set_shared_owner": lambda owner: None, "set_state": lambda *a, **k: None,
                  "issue_set": lambda *a, **k: None, "ledger": lambda **k: None, "RETRYABLE": ()}
        values.update(extra)
        return NS(**values)

    def lines(self):
        path = self.work / "places.log"
        return path.read_text().splitlines() if path.exists() else []

    def seed_waiting_place(self, number, why="waiting for CI checks"):
        path = self.work / "places-state.json"
        path.write_text(
            f'{{"last":{{"PR #{number}":["parked and keeps its place","waiting for CI checks"]}},'
            f'"held":{{"PR #{number}":"{why}"}},"limit":2}}'
        )


class RetryPassTests(Case):
    def resume(self, *, count=1, slot=True, stop=False, excluded=None, shared_candidates=True):
        pc = load_pc_module()
        for number in (12, 13, 14):
            path = self.work / "prs" / str(number) / "STATE.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"status": "WAITING-CI"}')
        remote_candidates = (
            [(number, {"status": "WAITING-CI"}) for number in (12, 13, 14)]
            if shared_candidates and excluded is None else []
        )
        if stop:
            (self.work / "STOP").write_text("")
        shared = pc.chain_engine.shared_steps
        with patch.object(pc, "WORK", self.work), patch.object(pc, "STOPFILE", self.work / "STOP"), \
                patch.object(pc, "DRY", False), patch.object(pc.CFG, "land_mode", "pr"), \
                patch.object(pc, "exclusion", return_value=excluded), \
                patch.object(pc, "pr_info", return_value={"state": "OPEN"}), \
                patch.object(pc, "resume_worker_limit", return_value=1), \
                patch.object(pc, "acquire_resume_worker_slot",
                             side_effect=lambda _: NS(close=lambda: None) if slot else None), \
                patch.object(shared, "init"), patch.object(shared, "remote_resume_candidates", return_value=remote_candidates), \
                patch.object(pc.chain_engine, "run", return_value="IDLE"):
            pc.shared_resume_all(types.SimpleNamespace(count=count, land=False))

    def test_f_pull_requests_left_out_of_a_pass_are_named_once(self):
        self.resume()
        self.resume()
        lines = self.lines()
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("PR #13 | not tried by the retry pass", lines[0])
        self.assertIn("takes only 1", lines[0])
        self.assertIn("PR #14", lines[1])

    def test_f_no_free_worker_is_a_reason(self):
        self.resume(count=None, slot=False)
        self.assertEqual(len(self.lines()), 3)
        self.assertIn("all resume workers are busy", self.lines()[0])

    def test_f_the_stop_file_is_a_reason(self):
        self.resume(count=None, stop=True)
        self.assertEqual(len(self.lines()), 3)
        self.assertIn("STOP file", self.lines()[0])

    def test_f_zero_count_says_once_that_the_pass_looked_at_none(self):
        self.resume(count=0)
        self.resume(count=0)
        (line,) = self.lines()
        self.assertIn("all waiting PRs | not tried by the retry pass", line)
        self.assertIn("--count 0", line)

    def test_f_an_excluded_save_without_a_waiting_claim_is_not_logged(self):
        self.resume(count=None, excluded="held by a person")
        self.assertEqual(self.lines(), [])

    def test_f_stale_local_waiter_without_shared_claim_is_not_logged(self):
        self.resume(shared_candidates=False)
        self.assertFalse(any("PR #13 | not tried by the retry pass" in line for line in self.lines()))

    def test_f_zero_count_does_not_query_github_or_remote_git(self):
        pc = load_pc_module()
        shared = pc.chain_engine.shared_steps
        path = self.work / "prs" / "12" / "STATE.json"
        path.parent.mkdir(parents=True)
        path.write_text('{"status": "WAITING-CI"}')
        with patch.object(pc, "WORK", self.work), patch.object(pc.CFG, "land_mode", "pr"), \
                patch.object(pc, "exclusion", return_value=None), \
                patch.object(shared, "_authority", return_value=NS()), \
                patch.object(shared, "_open_prs", return_value=[]) as open_prs, \
                patch.object(pc, "pr_info", return_value={"state": "OPEN"}) as pr_info:
            self.assertEqual(pc.shared_resume_all(types.SimpleNamespace(count=0, land=False)), [])
        self.assertFalse(pr_info.called)
        self.assertFalse(open_prs.called)

    def test_f_remote_only_excluded_pr_is_logged(self):
        from shared_authority import ClaimLifecycle

        pc = self.pc(
            REPO="o/r",
            RESUME_OWNED={"WAITING-CI"},
            CFG=NS(land_mode="pr", branch="main"),
            is_our_author=lambda _login: True,
            exclusion=lambda _number, _head: "manually excluded",
        )
        ctx = NS(pc=pc, external_context={}, external_entry="resume")
        authority = NS(read=lambda _resource: NS(record=NS(lifecycle=ClaimLifecycle.WAITING)))
        prs = [{"number": 77, "author": {"login": "chain-bot"}, "baseRefName": "main", "headRefName": "topic"}]
        with patch.object(shared_steps, "_authority", return_value=authority), \
                patch.object(shared_steps, "_open_prs", return_value=prs):
            self.assertEqual(shared_steps.remote_resume_candidates(ctx), [])
        (line,) = self.lines()
        self.assertIn("PR #77 | not tried by the retry pass", line)
        self.assertIn("manually excluded", line)

    def closed_during_resume(self, state="CLOSED"):
        """A resume pass that finds the parked PR #12 closed. Reading the shared claim only to log is a failure."""
        pc = load_pc_module()
        path = self.work / "prs" / "12" / "STATE.json"
        path.parent.mkdir(parents=True)
        path.write_text('{"status": "WAITING-CI"}')
        shared = pc.chain_engine.shared_steps
        reads = []
        with patch.object(pc, "WORK", self.work), patch.object(pc, "DRY", False), \
                patch.object(pc.CFG, "land_mode", "pr"), \
                patch.object(pc, "pr_info", return_value={"state": state}), \
                patch.object(pc, "die", return_value=state) as die, \
                patch.object(shared, "init"), \
                patch.object(shared, "_authority", return_value=NS(read=reads.append)), \
                patch.object(shared, "_open_prs", return_value=[]):
            results = pc.shared_resume_all(types.SimpleNamespace(count=None, land=False))
        die.assert_called_once_with(12, state, f"PR is {state}")
        self.assertEqual((results, reads), ([(12, state)], []))
        return self.lines()

    def test_b_closed_waiting_ci_pr_gives_back_its_place(self):
        self.seed_waiting_place(12)
        (line,) = self.closed_during_resume()
        self.assertIn("PR #12 | gave its place back | PR is CLOSED | places 0 of 2", line)

    def test_b_merged_waiting_ci_pr_gives_back_its_place(self):
        self.seed_waiting_place(12)
        (line,) = self.closed_during_resume("MERGED")
        self.assertIn("PR #12 | gave its place back | PR is MERGED | places 0 of 2", line)

    def test_b_closed_wait_uses_log_after_place_state_write_failed(self):
        self.seed_waiting_place(8)
        (self.work / "places.log").write_text(
            "2026-01-01 00:00:00 | PR #12 | parked and keeps its place | waiting for CI checks | places 2 of 2\n"
        )
        state_text = (self.work / "places-state.json").read_text()
        self.assertNotIn('"PR #12"', state_text)
        lines = self.closed_during_resume()
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("PR #12 | gave its place back | PR is CLOSED | places 1 of 2", lines[-1])

    def test_f_closed_pr_that_a_run_works_on_says_nothing(self):
        self.seed_waiting_place(12, "being worked on")
        self.assertEqual(self.closed_during_resume(), [])

    def test_f_closed_pr_without_a_known_place_says_nothing(self):
        self.assertEqual(self.closed_during_resume(), [])

    def test_f_excluded_open_pr_without_waiting_claim_is_not_logged(self):
        pc = self.pc(
            REPO="o/r",
            RESUME_OWNED={"WAITING-CI"},
            CFG=NS(land_mode="pr", branch="main"),
            is_our_author=lambda _login: True,
            exclusion=lambda _number, _head: "manually excluded",
        )
        ctx = NS(pc=pc, external_context={}, external_entry="resume")
        authority = NS(read=lambda _resource: None)
        prs = [{"number": 77, "author": {"login": "chain-bot"}, "baseRefName": "main", "headRefName": "topic"}]
        with patch.object(shared_steps, "_authority", return_value=authority), \
                patch.object(shared_steps, "_open_prs", return_value=prs):
            self.assertEqual(shared_steps.remote_resume_candidates(ctx), [])
        self.assertEqual(self.lines(), [])


class Store:
    def __init__(self, slots):
        self.registry = {"repository": "o/r", "slots": slots}

    def read_ref(self, ref):
        return "oid"

    def read_json(self, oid, name):
        return self.registry

    def write_json(self, value, name, **kwargs):
        return "new"

    def write_record(self, record, oid):
        return "rev"

    def compare_and_swap(self, changes):
        return True


def claim(number, lifecycle=ClaimLifecycle.CLAIMED, wake=None, kind=ResourceKind.PR):
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class Record:
        resource: object
        generation: str
        run_id: str
        lifecycle: object
        wake_condition: object = None
        pending_effect: object = None
        handoff_operation_id: object = None
        linked_resources: tuple = ()
        operation_id: str = "op"
        heartbeat_at_utc_ms: int = 0

    resource = ResourceIdentity("o/r", kind, number)
    return shared_authority.ClaimSnapshot(Record(resource, f"g{number}", "run", lifecycle, wake), "oid", resource.ref)


class VerifyTests(Case):
    def verify(self, others, limit):
        mine = claim(9)
        claims = {s.record.resource: s for s in [mine, *others]}
        authority = NS(
            store=Store([{"resource": s.record.resource.to_dict(), "generation": s.record.generation} for s in others]),
            read=claims.get, verify=lambda *a: True, release=lambda *a, **k: None,
            release_closed_pull_request=lambda _claim: None, _utc_ms_clock=lambda: 0,
            heartbeat_interval_seconds=900, missed_heartbeat_count=3)
        open_prs = [{"number": s.record.resource.number, "author": {"login": "chain-bot"}} for s in others
                    if s.record.lifecycle is not ClaimLifecycle.WAITING]  # a waiting one stands for a closed pull request
        ctx = NS(pc=self.pc(is_our_author=lambda _login: True), limits={"prs_at_once": limit, "max_open_prs": -1}, why="",
                 shared=NS(pr_snapshot=mine, pr_number=9, handoff=False))
        with patch.object(shared_steps, "_authority", return_value=authority), \
                patch.object(shared_steps, "_activate"), patch.object(shared_steps, "_open_prs", return_value=open_prs):
            return shared_steps._verify(ctx, "pr", delay=False)

    def test_a_taking_a_place_is_logged(self):
        self.assertIs(self.verify([claim(1)], 3), True)
        (line,) = self.lines()
        self.assertIn("PR #9 | took a place", line)
        self.assertIn("places 2 of 3", line)

    def test_unlimited_capacity_reports_the_effective_limit_and_count(self):
        import place_log

        place_log.note(
            self.pc(),
            "pr",
            8,
            place_log.TOOK,
            "an earlier reservation was counted",
            report={"limit": float("inf"), "holders": [("pr", 8, "being worked on")]},
        )
        self.assertIs(self.verify([], -1), True)
        line = self.lines()[-1]
        self.assertIn("places 2 of no limit", line)

    def test_e_a_full_house_names_the_holders(self):
        others = [claim(1), claim(2)]
        self.assertEqual(self.verify(others, 2), "capacity_full")
        (line,) = self.lines()
        self.assertIn("PR #9 | could not start", line)
        self.assertIn("all places are taken", line)
        self.assertIn("places 2 of 2", line)
        self.assertIn("#1 (being worked on)", line)
        self.assertIn("#2 (being worked on)", line)

    def test_b_capacity_check_reports_a_closed_waiting_ci_place(self):
        other = claim(1, ClaimLifecycle.WAITING, wake="status:WAITING-CI")
        self.assertIs(self.verify([other], 3), True)
        released = next(line for line in self.lines() if "PR #1 | gave its place back" in line)
        self.assertIn("no longer counted as an open chain PR", released)

    def test_a_repeated_write_reports_a_freed_place_once(self):
        import dataclasses

        import shared_capacity

        mine, closed = claim(9), claim(1)
        claims = {s.record.resource: s for s in (mine, closed)}

        def release(found):
            record = dataclasses.replace(found.record, lifecycle=ClaimLifecycle.RELEASED)
            claims[record.resource] = dataclasses.replace(found, record=record)

        store = Store([{"resource": closed.record.resource.to_dict(), "generation": closed.record.generation}])
        saved = json.dumps(store.registry)
        store.read_json = lambda *_args: json.loads(saved)  # a refused write leaves the saved list as it was
        answers = iter([False, True])
        store.compare_and_swap = lambda _changes: next(answers)
        authority = NS(store=store, read=claims.get, release_closed_pull_request=release, _utc_ms_clock=lambda: 0,
                       heartbeat_interval_seconds=900, missed_heartbeat_count=3)
        report = {}
        self.assertTrue(shared_capacity.reserve(authority, mine, max_focus=3, max_open_prs=-1, open_pr_count=set,
                                                open_pr_numbers=set, report=report))
        self.assertEqual(report["released"], [("pr", 1)])


class FinishTests(Case):
    def finish(
        self, status, group, *, why="", fail=None, kind="pr", work=None, checkpoint_status="confirmed"
    ):
        def change(*args, **kwargs):
            if fail:
                raise RuntimeError(fail)

        authority = NS(verify=lambda *a: True, release=change, park=change,
                       read=lambda resource: NS(record=NS(generation="g", run_id="r", checkpoint_oid="c",
                                                          pending_effect=None)))
        owner = NS(kind=kind, number=5, generation="g", run_id="r", resource="res", stopped=False,
                   authority=authority, supervisor=None, snapshot=None)
        pc = self.pc(pr_info=lambda *a, **k: {})
        if work:
            pc.WORK = work
        ctx = NS(pc=pc, why=why, node="end", counts={},
                 shared=NS(owner=owner, verified=True, config={"github": {}}))
        with patch.object(shared_steps, "_visibility", return_value=True), \
                patch.object(shared_steps, "_worker_is_active", return_value=False), \
                patch.object(shared_steps, "_final_parked_checkpoint",
                             return_value=NS(status=checkpoint_status, checkpoint_oid="c")), \
                patch.object(shared_steps, "_resting_state_fields", return_value={}):
            return shared_steps.finish(ctx, status, {"group": group})

    def test_b_giving_a_place_back_is_logged(self):
        self.finish("MERGED", "done")
        (line,) = self.lines()
        self.assertIn("PR #5 | gave its place back", line)
        self.assertIn("merged", line)

    def test_c_parking_says_why_and_whether_the_place_is_kept(self):
        self.finish("WAITING-CI", "waiting", why="checks are running")
        self.finish("AWAIT-HUMAN", "waiting", why="approval needed")
        first, second = self.lines()
        self.assertIn("parked and keeps its place", first)
        self.assertIn("waiting for CI checks", first)
        self.assertIn("checks are running", first)
        self.assertIn("parked and gave its place back", second)
        self.assertIn("waiting for a person", second)

    def test_g_a_failed_close_out_says_the_place_is_still_held(self):
        self.assertEqual(self.finish("MERGED", "done", fail="claim changed while releasing"), "RECOVERY-RETRY")
        (line,) = self.lines()
        self.assertIn("PR #5 | still holds its place", line)
        self.assertIn("claim changed while releasing", line)

    def test_unconfirmed_checkpoint_that_releases_place_says_it_was_released(self):
        self.assertEqual(self.finish("WAITING-CI", "waiting", checkpoint_status="unconfirmed"), "RECOVERY-RETRY")
        (line,) = self.lines()
        self.assertIn("PR #5 | gave its place back", line)
        self.assertNotIn("still holds its place", line)

    def test_h_a_rate_limit_is_named(self):
        self.finish("RECOVERY-RETRY", "parked", why="step x stopped: GitHub rate limit: paused until 10:00")
        (line,) = self.lines()
        self.assertIn("parked and gave its place back", line)
        self.assertIn("GitHub rate limit", line)

    def test_a_failed_write_does_not_stop_the_run(self):
        blocked = self.work / "file"
        blocked.write_text("not a folder")
        self.assertEqual(self.finish("MERGED", "done", work=blocked), "MERGED")


class TakeoverTests(Case):
    def test_d_taking_over_a_dead_run_is_logged(self):
        current = NS(record=NS(generation="g", pending_effect=None, resource="res"))
        authority = NS(read=lambda r: current, takeover=lambda *a, **k: current)
        ctx = NS(pc=self.pc(STOPFILE=self.work / "STOP"), why="",
                 shared=NS(selected={"kind": "pr", "number": 4}, stale_observation=NS(generation="g")))
        with patch.object(shared_steps, "_authority", return_value=authority), \
                patch.object(shared_steps, "_run_identity", return_value=("e", "r")), \
                patch.object(shared_steps, "_resource", return_value="res"), \
                patch.object(shared_steps, "_can_restore_claim", return_value=True), \
                patch.object(shared_steps, "_kind", return_value="pr"), \
                patch.object(shared_steps, "_number", return_value=4):
            self.assertEqual(shared_steps.shared_recover(ctx, {}), "pr", ctx.why)
        (line,) = self.lines()
        self.assertIn("PR #4 | taken over from a dead run", line)


class HandoffTests(Case):
    def test_failed_pr_owner_verification_says_issue_place_is_still_held(self):
        issue = NS(kind="issue", number=5, resource="issue", generation="g-i", run_id="i")
        pr_owner = NS(record=NS(resource="pr", generation="g-p", run_id="i"))
        authority = NS(verify=lambda *_: False)
        ctx = NS(pc=self.pc(), why="", shared=NS(owner=NS(kind="pr"), issue_owner=issue, handoff=True,
                                                  verified=True, pr_snapshot=pr_owner, pr_number=88))
        with patch.object(shared_steps, "_authority", return_value=authority):
            self.assertEqual(shared_steps.shared_release_issue(ctx, {}), "error")
        self.assertTrue(any("issue #5 | still holds its place" in line for line in self.lines()), self.lines())

    def test_error_after_handoff_release_does_not_say_issue_place_is_still_held(self):
        issue = NS(kind="issue", number=5, resource="issue", generation="g-i", run_id="i")
        pr_owner = NS(record=NS(resource="pr", generation="g-p", run_id="i", handoff_operation_id=None))
        authority = NS(verify=lambda *_: True, complete_handoff=lambda *_args, **_kwargs: pr_owner)
        ctx = NS(pc=self.pc(), why="", shared=NS(owner=NS(kind="pr"), issue_owner=issue, handoff=True,
                                                  verified=True, pr_snapshot=pr_owner, pr_number=88))
        with patch.object(shared_steps, "_authority", return_value=authority), \
                patch.object(shared_steps, "_deactivate", side_effect=RuntimeError("local owner cleanup failed")):
            self.assertEqual(shared_steps.shared_release_issue(ctx, {}), "error")
        lines = self.lines()
        self.assertTrue(any("issue #5 | gave its place back" in line for line in lines), lines)
        self.assertFalse(any("issue #5 | still holds its place" in line for line in lines), lines)

    def test_failed_issue_handoff_release_says_the_place_is_still_held(self):
        issue = NS(kind="issue", number=5, resource="issue", generation="g-i", run_id="i")
        pr_owner = NS(record=NS(resource="pr", generation="g-p", run_id="i"))

        def fail_handoff(*_args, **_kwargs):
            raise RuntimeError("handoff receipt unavailable")

        authority = NS(verify=lambda *_: True, complete_handoff=fail_handoff)
        ctx = NS(pc=self.pc(), why="", shared=NS(owner=NS(kind="pr"), issue_owner=issue, handoff=True,
                                                  verified=True, pr_snapshot=pr_owner, pr_number=88))
        with patch.object(shared_steps, "_authority", return_value=authority):
            self.assertEqual(shared_steps.shared_release_issue(ctx, {}), "error")
        (line,) = self.lines()
        self.assertIn("issue #5 | still holds its place", line)
        self.assertIn("handoff receipt unavailable", line)


class LineTests(Case):
    def note(self, *args, **kwargs):
        import place_log
        place_log.note(self.pc(), *args, **kwargs)

    def test_a_line_has_number_event_reason_and_places(self):
        self.note("pr", 7, "took a place", "a run started work on it",
                  report={"limit": 12, "holders": [("pr", 7, "being worked on")]})
        (line,) = self.lines()
        self.assertRegex(line, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \| PR #7 \| took a place \| ")
        self.assertIn("a run started work on it", line)
        self.assertIn("places 1 of 12", line)

    def test_the_same_skip_repeated_is_one_line(self):
        for _ in range(162):
            self.note("pr", 7, "not tried", "the STOP file is present")
        self.assertEqual(len(self.lines()), 1)
        self.note("pr", 7, "not tried", "all resume workers are busy")
        self.note("pr", 8, "not tried", "all resume workers are busy")
        self.assertEqual(len(self.lines()), 3)

    def test_a_failed_write_is_swallowed(self):
        import place_log
        blocked = self.work / "file"
        blocked.write_text("not a folder")
        place_log.note(self.pc(WORK=blocked), "pr", 7, "took", "x")
        place_log.note(NS(), "pr", 7, "took", "x")

    def test_state_write_failure_does_not_duplicate_event(self):
        import place_log
        write_text = Path.write_text
        failed = False

        def fail_once(path, *args, **kwargs):
            nonlocal failed
            if path.name == "places-state.json.tmp" and not failed:
                failed = True
                raise OSError("injected state write failure")
            return write_text(path, *args, **kwargs)

        with patch.object(Path, "write_text", fail_once):
            place_log.note(self.pc(), "pr", 7, place_log.TOOK, "a run started work on it")
        place_log.note(self.pc(), "pr", 7, place_log.TOOK, "a run started work on it")
        self.assertEqual(len(self.lines()), 1)

    def test_a_takeover_keeps_the_place_count(self):
        import place_log
        self.note("pr", 7, place_log.TOOK, "a run started work on it",
                  report={"limit": 2, "holders": [("pr", 7, "being worked on")]})
        self.note("pr", 7, place_log.TAKEN_OVER, "the earlier run stopped sending signs of life")
        self.assertIn("places 1 of 2", self.lines()[-1])

    def test_no_limit_survives_a_release(self):
        import place_log
        self.note("pr", 7, place_log.TOOK, "a run started work on it",
                  report={"limit": float("inf"), "holders": [("pr", 7, "being worked on")]})
        self.note("pr", 7, place_log.GAVE_BACK, "the run finished")
        self.assertIn("places 1 of no limit", self.lines()[0])
        self.assertIn("places 0 of no limit", self.lines()[1])


if __name__ == "__main__":
    unittest.main()
