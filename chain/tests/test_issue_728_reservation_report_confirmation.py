"""#728: an unconfirmed reservation must not appear in place counts."""

import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps
from shared_authority import ClaimLifecycle, ClaimSnapshot, ResourceIdentity, ResourceKind


def test_failed_registry_write_does_not_count_new_reservation(tmp_path):
    def resource(number):
        return ResourceIdentity("o/r", ResourceKind.PR, number)

    def snapshot(number, generation, lifecycle, wake=None):
        current = resource(number)
        return ClaimSnapshot(
            record=NS(
                resource=current,
                generation=generation,
                run_id="run",
                lifecycle=lifecycle,
                wake_condition=wake,
                pending_effect=None,
                linked_resources=(),
                handoff_operation_id=None,
                heartbeat_at_utc_ms=0,
            ),
            oid="oid",
            ref=current.ref,
        )

    waiting = snapshot(1, "g1", ClaimLifecycle.WAITING, "status:WAITING-CI")
    active = snapshot(8, "g8", ClaimLifecycle.WORKING)
    new = snapshot(9, "g9", ClaimLifecycle.CLAIMED)

    class Store:
        def read_ref(self, _ref):
            return "oid"

        def read_json(self, _oid, _name):
            return {
                "repository": "o/r",
                "slots": [
                    {"resource": resource(1).to_dict(), "generation": "g1"},
                    {"resource": resource(8).to_dict(), "generation": "g8"},
                ],
            }

        def write_json(self, *_args, **_kwargs):
            raise OSError("failed before capacity CAS")

    snapshots = {resource(1): waiting, resource(8): active, resource(9): new}
    authority = NS(
        store=Store(),
        verify=lambda *_args: True,
        read=lambda item: snapshots[item],
        release_closed_pull_request=lambda _claim: None,
        _utc_ms_clock=lambda: 0,
        heartbeat_interval_seconds=900,
        missed_heartbeat_count=3,
    )
    pc = NS(
        WORK=tmp_path,
        DRY=False,
        LIM={"prs_at_once": 2, "max_open_prs": -1},
        log=lambda _line: None,
        is_our_author=lambda _login: True,
    )
    ctx = NS(
        pc=pc,
        limits={"prs_at_once": 2, "max_open_prs": -1},
        why="",
        shared=NS(pr_snapshot=new, pr_number=9, handoff=False),
    )
    (tmp_path / "places-state.json").write_text(
        '{"last":{"PR #1":["parked and keeps its place","waiting for CI checks"],'
        '"PR #8":["took a place","a run started work on it"]},'
        '"held":{"PR #1":"waiting for CI checks","PR #8":"being worked on"},"limit":2}'
    )
    (tmp_path / "places.log").write_text(
        "2026-01-01 | PR #1 | parked and keeps its place | waiting | places 2 of 2\n"
    )

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(shared_steps, "_authority", lambda _ctx: authority)
        monkeypatch.setattr(shared_steps, "_open_prs",
                            lambda *_args, **_kwargs: [{"number": 8, "author": {"login": "chain-bot"}}])
        assert shared_steps._verify(ctx, "pr", delay=False) is None

    line = next(
        line
        for line in (tmp_path / "places.log").read_text().splitlines()
        if "PR #9 | place outcome unconfirmed" in line
    )
    assert "places 1 of 2" in line, line


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
