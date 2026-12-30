"""#910: with all places taken, a free thread takes a finished pull request that has a place before one that was refused."""
import fixture_config  # noqa: F401,I001

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps


def claim(lifecycle, stage, wake=None):
    return SimpleNamespace(oid="a" * 40, record=SimpleNamespace(
        lifecycle=lifecycle, stage=stage, wake_condition=wake, pending_effect=None, linked_resources=(), generation="g",
        resource=SimpleNamespace(kind=SimpleNamespace(value="pr"), number=81)))


REFUSED = claim("released", "capacity-full")
PARKED = claim("waiting", "ci_pending", "status:WAITING-CI")


class PlaceFirst(unittest.TestCase):
    def setUp(self):
        self.logs = []
        self.ctx = SimpleNamespace(shared=SimpleNamespace(settled_pr_number=None), external_entry="auto", external_context={}, why="",
                                   pc=SimpleNamespace(log=self.logs.append, CFG=SimpleNamespace(land_mode="pr")))

    def pick(self, claims, finished):
        """The number that one look takes from these claims, in ranked order."""
        rows = [{"number": number} for number in claims]
        self.read = []

        def look(_ctx, _kind, number):
            self.read.append(number)
            return "ready", claims[number], None

        with mock.patch.object(shared_steps, "_read_candidate_claim", side_effect=look), \
                mock.patch.object(shared_steps, "_resting_claim_wake_satisfied", return_value=True):
            row = shared_steps._first_available(self.ctx, "pr", rows, preferred_numbers=finished)
        return row and row["number"]

    def test_the_one_with_a_place_goes_before_the_refused_one(self):
        self.assertEqual(self.pick({81: REFUSED, 82: PARKED}, {81, 82}), 82)
        self.assertEqual(self.pick({81: REFUSED, 82: REFUSED, 83: PARKED}, {81, 82, 83}), 83)

    def test_the_ranked_order_holds_within_each_group(self):
        self.assertEqual(self.pick({81: PARKED, 82: PARKED}, {81, 82}), 81)
        self.assertEqual(self.pick({81: REFUSED, 82: REFUSED}, {81, 82}), 81)

    def test_a_refused_one_is_still_tried_before_one_with_open_checks(self):
        self.assertEqual(self.pick({80: None, 81: REFUSED, 82: None}, {81}), 81)
        self.assertEqual(self.read, [80, 81])  # after a refused one, only finished ones are worth a look

    def test_an_unreadable_approval_save_path_is_logged_without_crashing_selection(self):
        self.ctx.pc.HUMAN_LABEL = "human-approved"

        class DeniedPath:
            def exists(self):
                raise PermissionError("permission denied")

        self.ctx.pc.state_path = lambda _number: DeniedPath()
        row = {"number": 81, "labels": [{"name": "human-approved"}]}
        with mock.patch.object(shared_steps, "_read_candidate_claim", return_value=("ready", REFUSED, None)):
            selected = shared_steps._first_available(self.ctx, "pr", [row], preferred_numbers={81})

        self.assertEqual(selected, row)
        self.assertEqual(len(self.logs), 1, self.logs)
        self.assertIn("permission denied", self.logs[0])

    def test_a_known_settled_head_does_not_poll_checks_again(self):
        head = "a" * 40
        saved = SimpleNamespace(
            exists=lambda: True,
            read_text=lambda: f'{{"status":"WAITING-CI","ci_wait":"review","head":"{head}","ci_settled":"{head}"}}',
        )
        self.ctx.pc.state_path = lambda _number: saved
        self.ctx.pc.pr_info = mock.Mock(return_value={"headRefOid": head})
        self.ctx.pc.branch_head = lambda info: info["headRefOid"]
        self.ctx.pc.ci_pending = mock.Mock(side_effect=TimeoutError("temporary check read timeout"))
        row = {"number": 81, "headRefOid": head, "labels": []}
        snapshot = claim("waiting", "ci_pending", "status:WAITING-CI")

        with mock.patch.multiple(
            shared_steps,
            _read_candidate_claim=lambda *_args: ("ready", snapshot, None),
            _limit_park=lambda *_args: False,
            _read_remote_checkpoint=lambda *_args: None,
            claim_status_mismatch=lambda *_args: None,
            _clear_checkpoint_mismatch_reason=lambda *_args: None,
            _machine_park_wakes=lambda *_args: None,
        ):
            selected = shared_steps._first_available(
                self.ctx, "pr", [row], preferred_numbers={81}, prefer_woken=True
            )

        self.assertEqual(selected, row)
        self.ctx.pc.ci_pending.assert_not_called()

    def test_an_approved_one_keeps_its_turn(self):
        self.ctx.shared.approved_prs = {81}  # its landing needs no free place (#835)
        self.assertEqual(self.pick({81: REFUSED, 82: PARKED}, {81, 82}), 81)

    def test_an_approval_for_an_old_head_does_not_preempt_a_pr_with_a_place(self):
        saved = SimpleNamespace(
            exists=lambda: True,
            read_text=lambda: '{"status":"AWAIT-HUMAN","gate_at":"2026-01-01T10:00:00Z","gate_head":"old"}',
        )
        self.ctx.pc.HUMAN_LABEL = "human-approved"
        self.ctx.pc.state_path = lambda _number: saved
        self.ctx.pc.human_signal = lambda *_args: ("approved", "2026-01-01T11:00:00Z")
        self.ctx.shared.approved_prs = set()
        stale = {"number": 81, "headRefOid": "new", "labels": [{"name": "human-approved"}]}

        shared_steps._approved_here(self.ctx, stale)

        self.assertEqual(self.pick({81: REFUSED, 82: PARKED}, {81, 82}), 82)

    def test_a_parked_one_that_no_pass_looked_at_goes_before_the_refused_one(self):
        rows = [{"number": 81}, {"number": 82}]
        self.ctx.pc.NO_BUILD = SimpleNamespace(exists=lambda: False)
        for parked, expected in ((rows[1], 82), (None, 81)):
            with self.subTest(parked=parked), mock.patch.multiple(
                    shared_steps, _open_prs=lambda _ctx: rows, _open_issues=lambda _ctx: [], _settings=lambda *_args: {},
                    _pr_is_candidate=lambda _ctx, row: row["number"] == 81, _rank_open_prs=lambda *_args: None,
                    _checks_finished_here=lambda _ctx, row: row["number"] == 81,
                    _read_candidate_claim=lambda *_args: ("ready", REFUSED, None),
                    _parked_pr_with_finished_checks=lambda *_args, _parked=parked: _parked):
                self.assertEqual(shared_steps._choose(self.ctx)["number"], expected)

    def test_a_refused_pr_found_by_the_check_scan_does_not_hide_one_with_a_place(self):
        heads = {81: "a" * 40, 82: "b" * 40}
        saved = {
            number: {"status": "WAITING-CI", "ci_wait": "review", "head": head}
            for number, head in heads.items()
        }
        rows = [{"number": number, "headRefOid": head} for number, head in heads.items()]
        claims = {81: REFUSED, 82: PARKED}
        self.ctx.pc.DRY = False
        self.ctx.pc.resume_worker_limit = lambda: 2
        self.ctx.pc.exclusion = lambda *_args: None
        self.ctx.pc.state_path = lambda number: SimpleNamespace(
            exists=lambda: True,
            read_text=lambda: json.dumps(saved[number]),
        )
        self.ctx.pc.leave_settled_to_a_thread = lambda number, _state: saved[number].update(
            ci_settled=heads[number]
        )

        with mock.patch.multiple(
            shared_steps,
            _read_candidate_claim=lambda _ctx, _kind, number: ("ready", claims[number], None),
            _rank_open_prs=lambda _ctx, ranked, _issues, _order: None,
            _pr_is_candidate=lambda _ctx, _row: True,
        ):
            selected = shared_steps._parked_pr_with_finished_checks(
                self.ctx, rows, set(), {}, []
            )

        self.assertEqual(selected["number"], 82)

    def test_selection_logs_a_non_object_local_save(self):
        saved = SimpleNamespace(exists=lambda: True, read_text=lambda: "[]")
        self.ctx.pc.NO_BUILD = SimpleNamespace(exists=lambda: False)
        self.ctx.pc.state_path = lambda _number: saved
        self.ctx.pc.exclusion = lambda *_args: None
        pr = {"number": 81, "headRefOid": "a" * 40, "labels": []}
        issue = {"number": 90, "labels": [{"name": "priority/p0"}]}

        def rank(_ctx, prs, _issues, _order):
            for row in prs:
                row["prio"] = 2

        with mock.patch.multiple(
            shared_steps,
            _open_prs=lambda _ctx: [pr],
            _open_issues=lambda _ctx: [issue],
            _pr_is_candidate=lambda *_args: True,
            _settings=lambda _ctx, name: (
                {"urgent_issue_priorities": ["priority/p0"]}
                if name == "shared_select"
                else {"priority_order": ["priority/p0", "priority/p1", "priority/p2"]}
            ),
            _rank_open_prs=rank,
            _read_candidate_claim=lambda *_args: ("ready", None, None),
            _eligible_issues=lambda *_args: [issue],
            _handoff_retry_candidates=lambda *_args: [],
            _has_repro=lambda *_args: True,
            _open_pr_places_full=lambda *_args: False,
            _priority=lambda row, _order: 0 if row is issue else 2,
        ):
            selected = shared_steps._choose(self.ctx)

        self.assertEqual(selected, {"kind": "issue", "number": 90, "issue": issue})
        self.assertTrue(self.logs)
        self.assertIn("saved state is not an object", self.logs[-1])

    def test_checks_that_cannot_be_read_leave_a_reason_in_the_log(self):
        saved = {"status": "WAITING-CI", "ci_wait": "review", "head": "b" * 40}
        remote = SimpleNamespace(claim_snapshot=PARKED, manifest={"workflow_state": {"saved_state": saved}})
        self.ctx.pc.pr_info = mock.Mock(side_effect=RuntimeError("TLS handshake timeout"))
        selected = {"kind": "pr", "number": 81}
        with mock.patch.object(shared_steps, "_limit_park", return_value=False), \
                mock.patch.object(shared_steps, "_clear_checkpoint_mismatch_reason"), \
                mock.patch.object(shared_steps, "claim_status_mismatch", return_value=None), \
                mock.patch.object(shared_steps, "_machine_park_wakes", return_value=None):
            with mock.patch.object(shared_steps, "_read_remote_checkpoint", return_value=remote):
                self.assertEqual(shared_steps._wake_satisfied(self.ctx, selected, PARKED), (True, False))
            with mock.patch.object(shared_steps, "_read_remote_checkpoint", side_effect=RuntimeError("could not read refs")):
                self.assertEqual(shared_steps._wake_satisfied(self.ctx, selected, PARKED), (True, False))
        self.assertEqual(len(self.logs), 2, self.logs)
        self.assertRegex(self.logs[0], r"#81 .*TLS handshake timeout")
        self.assertRegex(self.logs[1], r"#81 .*could not read refs")


class EveryUnreadableThingLeavesAReason(unittest.TestCase):
    """Whatever cannot be read while a parked one is looked at, the log names the number and the reason, once."""

    def setUp(self):
        self.logs = []
        self.broken = RuntimeError("TLS handshake timeout")
        pc = SimpleNamespace(log=self.logs.append, pr_info=mock.Mock(side_effect=self.broken), RETRYABLE=("STACK-DOWN",),
                             branch_head=lambda info: info["headRefOid"], human_signal=lambda *_args: ("waiting", ""),
                             local_issue_reconsiderable=lambda _number: True, CFG=SimpleNamespace(land_mode="pr"))
        self.ctx = SimpleNamespace(pc=pc, external_entry="auto", external_context={}, shared=SimpleNamespace(), why=None)

    def claim(self, condition, kind="pr"):
        resource = SimpleNamespace(kind=SimpleNamespace(value=kind), number=81)
        return SimpleNamespace(oid="c", record=SimpleNamespace(
            resource=resource, lifecycle=SimpleNamespace(value="waiting"), wake_condition=condition, pending_effect=None,
            park_reason=None, handoff_status=None, generation="g", wake_updated_at_utc_ms=None))

    def assert_one_reason(self, case):
        self.assertEqual(len(self.logs), 1, (case, self.logs))
        self.assertRegex(self.logs.pop(), r"^#81 passed over: .*could not be read: TLS handshake timeout$", case)

    def test_a_pull_request_in_every_parked_state(self):
        for status in ("POLICY-HOLD", "RECOVERY-RETRY", "AWAIT-HUMAN", "WAITING-CI", "LAND-STOPPED", "RESTING"):
            claim = self.claim(f"status:{status}")
            state = {"status": status, "head": "a" * 40}
            remote = SimpleNamespace(claim_snapshot=claim, manifest={"workflow_state": {"saved_state": state}})
            with mock.patch.multiple(shared_steps, _limit_park=lambda *_args: False, claim_status_mismatch=lambda *_args: None,
                                     _clear_checkpoint_mismatch_reason=lambda *_args: None,
                                     _machine_park_wakes=lambda *_args: None,
                                     _read_remote_checkpoint=lambda *_args, _remote=remote: _remote):
                self.assertEqual(shared_steps._wake_satisfied(self.ctx, {"kind": "pr", "number": 81}, claim), (True, False))
            self.assert_one_reason(status)

    def test_a_pull_request_that_the_chain_itself_parked(self):
        selected = {"kind": "pr", "number": 81}
        self.assertFalse(shared_steps._machine_park_wakes(self.ctx, selected, self.claim("status:STACK-DOWN"), {"head": "a" * 40}))
        self.assert_one_reason("STACK-DOWN")
        with mock.patch.object(shared_steps, "_person_park", return_value=("why", 1.0)):
            self.assertFalse(shared_steps._park_released(self.ctx, 81, self.claim("status:NEEDS-PERSON")))
        self.assert_one_reason("NEEDS-PERSON")

    def test_an_issue(self):
        selected = {"kind": "issue", "number": 81}
        with mock.patch.object(shared_steps, "_confirmed_waiting_revision", side_effect=self.broken), \
                mock.patch.object(shared_steps, "_limit_park", return_value=False):
            for condition in ("build-error-until:1", "preflight-pr:5", "status:BUILD-FAILED"):
                self.assertEqual(shared_steps._wake_satisfied(self.ctx, selected, self.claim(condition, "issue")), (True, False))
                self.assert_one_reason(condition)
        with mock.patch.object(shared_steps, "_confirmed_waiting_revision", side_effect=self.broken), \
                mock.patch.object(shared_steps, "_limit_park", return_value=True):
            self.assertFalse(shared_steps._issue_rate_limit_wakes(self.ctx, self.claim("status:RECOVERY-RETRY", "issue")))
            self.assert_one_reason("rate limit")
        absent = SimpleNamespace(exists=lambda: False)
        self.ctx.pc.__dict__.update(STOPFILE=absent, NO_BUILD=absent)
        with mock.patch.object(shared_steps, "_confirmed_waiting_revision", side_effect=self.broken), \
                mock.patch.object(shared_steps, "_is_handoff_retry_park", return_value=True):
            self.assertIsNone(shared_steps._confirmed_handoff_retry(self.ctx, self.claim("status:RECOVERY-RETRY", "issue"), automatic=False))
        self.assert_one_reason("handoff")

    def test_a_local_save_that_cannot_be_read(self):
        row = {"number": 81, "headRefOid": "a" * 40, "headRefName": "x", "author": {"login": "me"}, "state": "OPEN"}
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(shared_steps, "_targets_configured_base", return_value=True):
            save = Path(folder) / "STATE.json"
            self.ctx.pc.__dict__.update(state_path=lambda _number: save, exclusion=lambda *_args: None, DRY=False,
                                        batch_pr_reason=lambda *_args: None, is_our_author=lambda _login: True)
            looks = (lambda: shared_steps._checks_finished_here(self.ctx, row), lambda: shared_steps._pr_is_candidate(self.ctx, row),
                     lambda: shared_steps._parked_pr_with_finished_checks(self.ctx, [row], (), {}, ()))
            self.assertFalse(looks[0]())
            self.assertIsNone(looks[2]())
            self.assertEqual(self.logs, [], "a pull request without a save is the normal case")
            save.write_text("{")
            for look in looks:
                self.assertFalse(look())
                self.assertEqual(len(self.logs), 1, self.logs)
                self.assertRegex(self.logs.pop(), r"^#81 passed over: its saved work could not be read: ")

    def test_a_local_save_with_non_object_json_is_passed_over(self):
        selected = {"kind": "pr", "number": 81}
        parked = self.claim("status:WAITING-CI")
        with tempfile.TemporaryDirectory() as folder:
            save = Path(folder) / "STATE.json"
            save.write_text("[]")
            self.ctx.pc.state_path = lambda _number: save
            with mock.patch.multiple(
                shared_steps,
                _limit_park=lambda *_args: False,
                _read_remote_checkpoint=lambda *_args: None,
                claim_status_mismatch=lambda *_args: None,
                _clear_checkpoint_mismatch_reason=lambda *_args: None,
                _machine_park_wakes=lambda *_args: None,
            ):
                self.assertEqual(shared_steps._wake_satisfied(self.ctx, selected, parked), (True, False))
        self.assertEqual(len(self.logs), 1, self.logs)
        self.assertEqual(
            self.logs.pop(),
            "#81 passed over: its saved work could not be read: saved state is not an object",
        )

    def test_resume_scan_logs_non_object_local_save(self):
        with tempfile.TemporaryDirectory() as folder:
            save = Path(folder) / "81" / "STATE.json"
            save.parent.mkdir()
            save.write_text("[]")
            self.ctx.pc.pr_state_files = lambda: [save]
            self.ctx.pc.state_path = lambda _number: save
            self.ctx.pc.RESUME_OWNED = {"WAITING-CI"}

            with mock.patch.object(shared_steps, "remote_resume_candidates", return_value=[]):
                self.assertEqual(shared_steps._resume_candidates(self.ctx), [])

        self.assertEqual(len(self.logs), 1, self.logs)
        self.assertIn("saved state is not an object", self.logs[0])

    def test_resume_scan_logs_object_with_invalid_status_type(self):
        with tempfile.TemporaryDirectory() as folder:
            save = Path(folder) / "81" / "STATE.json"
            save.parent.mkdir()
            save.write_text('{"status": []}')
            self.ctx.pc.pr_state_files = lambda: [save]
            self.ctx.pc.state_path = lambda _number: save
            self.ctx.pc.RESUME_OWNED = ("WAITING-CI",)

            with mock.patch.object(shared_steps, "remote_resume_candidates", return_value=[]):
                self.assertEqual(shared_steps._resume_candidates(self.ctx), [])

        self.assertEqual(len(self.logs), 1, self.logs)
        self.assertIn("saved status is not a string", self.logs[0])

    def test_resume_dispatch_logs_non_object_local_save(self):
        with tempfile.TemporaryDirectory() as folder:
            save = Path(folder) / "STATE.json"
            save.write_text("[]")
            self.ctx.pc.STOPFILE = SimpleNamespace(exists=lambda: False)
            self.ctx.pc.state_path = lambda _number: save
            self.ctx.pr = 81
            self.ctx.external_entry = "resume"
            self.ctx.shared = SimpleNamespace(
                verified=True,
                owner=SimpleNamespace(kind="pr"),
                restored_state={},
            )

            result = shared_steps.shared_resume_dispatch(self.ctx, None)

        self.assertEqual(result, "unknown")
        self.assertEqual(len(self.logs), 1, self.logs)
        self.assertIn("saved state is not an object", self.logs[0])

    def test_preview_does_not_crash_on_non_object_local_save(self):
        with tempfile.TemporaryDirectory() as folder:
            save = Path(folder) / "81" / "STATE.json"
            save.parent.mkdir()
            save.write_text("[]")
            row = {
                "number": 81,
                "labels": [{"name": "chain/needs-person"}],
                "additions": 0,
                "deletions": 0,
                "files": [],
            }
            pc = SimpleNamespace(
                log=self.logs.append,
                NEEDS_PERSON_LABEL="chain/needs-person",
                state_path=lambda _number: save,
            )
            with (
                mock.patch.object(shared_steps.config, "SHARED_CONFIG", {}),
                mock.patch.object(
                    shared_steps,
                    "_stacked_reason",
                    side_effect=AssertionError("preview rows without same-repository metadata are not stacked"),
                ),
                mock.patch.multiple(
                    shared_steps,
                    _open_prs=lambda *_args, **_kwargs: [row],
                    _open_issues=lambda *_args: [],
                    _settings=lambda *_args: {"priority_order": []},
                    _rank_open_prs=lambda *_args: None,
                    _pr_is_candidate=lambda *_args: False,
                ),
            ):
                result = shared_steps.preview_prs(pc)

        self.assertEqual(result[0]["owner"], "excluded by PR eligibility or saved workflow state")
        self.assertTrue(self.logs)


if __name__ == "__main__":
    unittest.main()
