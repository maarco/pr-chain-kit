"""#910: with all places taken, a free thread takes a finished pull request that has a place before one that was refused."""
import fixture_config  # noqa: F401,I001

import sys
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

    def test_an_approved_one_keeps_its_turn(self):
        self.ctx.shared.approved_prs = {81}  # its landing needs no free place (#835)
        self.assertEqual(self.pick({81: REFUSED, 82: PARKED}, {81, 82}), 81)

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


if __name__ == "__main__":
    unittest.main()
