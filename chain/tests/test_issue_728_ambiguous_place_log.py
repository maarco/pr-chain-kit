"""#728: place logs distinguish unconfirmed shared-state transitions from confirmed holds."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps
from shared_authority import ResourceIdentity, ResourceKind


def pc(work):
    return NS(
        WORK=work,
        DRY=False,
        LIM={"prs_at_once": 2},
        STOPFILE=NS(exists=lambda: False),
        log=lambda _line: None,
        set_shared_owner=lambda _owner: None,
        set_state=lambda *_args, **_kwargs: None,
        issue_set=lambda *_args, **_kwargs: None,
        ledger=lambda **_kwargs: None,
        RETRYABLE=(),
    )


def seed_place(work, label):
    state = {
        "last": {label: ["took a place", "work started"]},
        "held": {label: "being worked on"},
        "limit": 2,
    }
    (work / "places-state.json").write_text(json.dumps(state))
    (work / "places.log").write_text(
        f"2026-01-01 00:00:00 | {label} | took a place | work started | places 1 of 2\n"
    )


def lines(work):
    return (work / "places.log").read_text().splitlines()


def test_handoff_response_lost_after_issue_release_is_unconfirmed(tmp_path):
    seed_place(tmp_path, "issue #5")
    issue = NS(kind="issue", number=5, resource="issue", generation="gi", run_id="i")
    pr = NS(record=NS(resource="pr", generation="gp", run_id="i", handoff_operation_id="op"))
    committed = []

    def complete(*_args, **_kwargs):
        committed.append(True)
        raise OSError("response lost after remote release")

    authority = NS(verify=lambda *_args: True, complete_handoff=complete)
    ctx = NS(
        pc=pc(tmp_path),
        why="",
        shared=NS(
            owner=NS(kind="pr"),
            issue_owner=issue,
            handoff=True,
            verified=True,
            pr_snapshot=pr,
            pr_number=88,
        ),
    )
    with patch.object(shared_steps, "_authority", return_value=authority):
        assert shared_steps.shared_release_issue(ctx, {}) == "error"
    assert committed
    assert any("issue #5 | place outcome unconfirmed" in line for line in lines(tmp_path))
    assert not any("issue #5 | still holds its place" in line for line in lines(tmp_path))


def test_final_release_response_lost_is_unconfirmed(tmp_path):
    seed_place(tmp_path, "PR #5")
    committed = []

    def release(*_args, **_kwargs):
        committed.append(True)
        raise OSError("response lost after remote release")

    authority = NS(verify=lambda *_args: True, release=release)
    owner = NS(
        kind="pr",
        number=5,
        generation="g",
        run_id="r",
        resource="resource",
        stopped=False,
        authority=authority,
        supervisor=None,
        snapshot=None,
    )
    ctx = NS(pc=pc(tmp_path), why="", node="end", counts={},
             shared=NS(owner=owner, verified=True, config={"github": {}}))
    with patch.object(shared_steps, "_visibility", return_value=True), \
            patch.object(shared_steps, "_worker_is_active", return_value=False), \
            patch.object(shared_steps, "_resting_state_fields", return_value={}):
        assert shared_steps.finish(ctx, "MERGED", {"group": "done"}) == "RECOVERY-RETRY"
    assert committed
    assert any("PR #5 | place outcome unconfirmed" in line for line in lines(tmp_path))
    assert not any("PR #5 | still holds its place" in line for line in lines(tmp_path))


def test_final_release_followed_by_local_cleanup_error_stays_released(tmp_path):
    seed_place(tmp_path, "PR #5")
    owner = NS(
        kind="pr",
        number=5,
        generation="g",
        run_id="r",
        resource="resource",
        stopped=False,
        authority=NS(verify=lambda *_args: True, release=lambda *_args, **_kwargs: None),
        supervisor=None,
        snapshot=None,
    )
    ctx = NS(pc=pc(tmp_path), why="", node="end", counts={},
             shared=NS(owner=owner, verified=True, config={"github": {}}))
    real_deactivate = shared_steps._deactivate
    failed = []

    def fail_once(value):
        if not failed:
            failed.append(True)
            raise RuntimeError("local cleanup failed after release")
        real_deactivate(value)

    with patch.object(shared_steps, "_visibility", return_value=True), \
            patch.object(shared_steps, "_worker_is_active", return_value=False), \
            patch.object(shared_steps, "_resting_state_fields", return_value={}), \
            patch.object(shared_steps, "_deactivate", side_effect=fail_once):
        assert shared_steps.finish(ctx, "MERGED", {"group": "done"}) == "RECOVERY-RETRY"
    assert any("PR #5 | gave its place back" in line for line in lines(tmp_path))
    assert not any("PR #5 | still holds its place" in line for line in lines(tmp_path))


def test_intake_release_response_lost_is_unconfirmed(tmp_path):
    seed_place(tmp_path, "issue #5")
    committed = []

    def release(*_args, **_kwargs):
        committed.append(True)
        raise OSError("response lost after remote release")

    owner = NS(kind="issue", number=5, resource="resource", generation="g", run_id="r",
               supervisor=None, authority=NS(release=release))
    ctx = NS(pc=pc(tmp_path), why="", shared=NS(owner=owner))
    assert shared_steps._release_issue_after_intake_check(ctx, 5, "dependency intake ended") == "error"
    assert committed
    assert any("issue #5 | place outcome unconfirmed" in line for line in lines(tmp_path))
    assert not any("issue #5 | still holds its place" in line for line in lines(tmp_path))


def test_capacity_reservation_response_lost_is_unconfirmed(tmp_path):
    seed_place(tmp_path, "PR #9")
    resource = ResourceIdentity("o/r", ResourceKind.PR, 9)
    snapshot = NS(record=NS(resource=resource, generation="g", run_id="r"))
    authority = NS(verify=lambda *_args: True)
    ctx = NS(pc=pc(tmp_path), limits={"prs_at_once": 2, "max_open_prs": -1}, why="",
             shared=NS(pr_snapshot=snapshot, pr_number=9, handoff=False))
    committed = []

    def reserve(*_args, **_kwargs):
        committed.append(True)
        raise OSError("response lost after capacity reservation")

    with patch.object(shared_steps, "_authority", return_value=authority), \
            patch("shared_capacity.reserve", side_effect=reserve):
        assert shared_steps._verify(ctx, "pr", delay=False) is None
    assert committed
    assert any("PR #9 | place outcome unconfirmed" in line for line in lines(tmp_path))
    assert not any("PR #9 | could not start" in line for line in lines(tmp_path))


def test_unconfirmed_new_reservation_keeps_last_confirmed_place_count(tmp_path):
    seed_place(tmp_path, "PR #8")
    state_path = tmp_path / "places-state.json"
    state = json.loads(state_path.read_text())
    state["limit"] = 3
    state_path.write_text(json.dumps(state))
    resource = ResourceIdentity("o/r", ResourceKind.PR, 9)
    snapshot = NS(record=NS(resource=resource, generation="g", run_id="r"))
    authority = NS(verify=lambda *_args: True)
    ctx = NS(pc=pc(tmp_path), limits={"prs_at_once": 3, "max_open_prs": -1}, why="",
             shared=NS(pr_snapshot=snapshot, pr_number=9, handoff=False))

    with patch.object(shared_steps, "_authority", return_value=authority), \
            patch("shared_capacity.reserve", side_effect=OSError("response lost before reservation was confirmed")):
        assert shared_steps._verify(ctx, "pr", delay=False) is None
    line = next(line for line in lines(tmp_path) if "PR #9 | place outcome unconfirmed" in line)
    assert "places 1 of 3" in line, line


def test_takeover_does_not_turn_unknown_reservation_count_into_exact_count(tmp_path):
    resource = ResourceIdentity("o/r", ResourceKind.PR, 8)
    snapshot = NS(record=NS(resource=resource, generation="g8", run_id="r8"))
    authority = NS(verify=lambda *_args: True)
    reservation_ctx = NS(
        pc=pc(tmp_path),
        limits={"prs_at_once": 2, "max_open_prs": -1},
        why="",
        shared=NS(pr_snapshot=snapshot, pr_number=8, handoff=False),
    )
    committed = []

    def reserve_after_commit(*_args, **_kwargs):
        committed.append(True)
        raise OSError("reservation response lost after commit")

    with patch.object(shared_steps, "_authority", return_value=authority), \
            patch("shared_capacity.reserve", side_effect=reserve_after_commit):
        assert shared_steps._verify(reservation_ctx, "pr", delay=False) is None
    assert committed

    current = NS(record=NS(generation="g2", pending_effect=None, resource="resource"))
    takeover_authority = NS(read=lambda _resource: current, takeover=lambda *_args, **_kwargs: current)
    recovery_ctx = NS(
        pc=reservation_ctx.pc,
        why="",
        shared=NS(selected={"kind": "pr", "number": 2}, stale_observation=NS(generation="g2")),
    )
    with patch.object(shared_steps, "_authority", return_value=takeover_authority), \
            patch.object(shared_steps, "_run_identity", return_value=("e", "r2")), \
            patch.object(shared_steps, "_resource", return_value="resource"), \
            patch.object(shared_steps, "_can_restore_claim", return_value=True), \
            patch.object(shared_steps, "_kind", return_value="pr"), \
            patch.object(shared_steps, "_number", return_value=2):
        assert shared_steps.shared_recover(recovery_ctx, {}) == "pr"

    log_path = tmp_path / "places.log"
    assert log_path.exists(), "the confirmed takeover should be logged"
    line = log_path.read_text().splitlines()[-1]
    assert "places not counted yet, limit 2" in line, line


def test_unlimited_take_does_not_turn_unknown_reservation_count_exact(tmp_path):
    first = ResourceIdentity("o/r", ResourceKind.PR, 8)
    first_snapshot = NS(record=NS(resource=first, generation="g8", run_id="r8"))
    authority = NS(verify=lambda *_args: True)
    first_ctx = NS(
        pc=pc(tmp_path),
        limits={"prs_at_once": 2, "max_open_prs": -1},
        why="",
        shared=NS(pr_snapshot=first_snapshot, pr_number=8, handoff=False),
    )
    committed = []

    def reserve_after_commit(*_args, **_kwargs):
        committed.append(True)
        raise OSError("reservation response lost after commit")

    with patch.object(shared_steps, "_authority", return_value=authority), \
            patch("shared_capacity.reserve", side_effect=reserve_after_commit):
        assert shared_steps._verify(first_ctx, "pr", delay=False) is None
    assert committed

    second = ResourceIdentity("o/r", ResourceKind.PR, 9)
    second_snapshot = NS(record=NS(resource=second, generation="g9", run_id="r9"))
    second_ctx = NS(
        pc=first_ctx.pc,
        limits={"prs_at_once": -1, "max_open_prs": -1},
        why="",
        shared=NS(pr_snapshot=second_snapshot, pr_number=9, handoff=False),
    )

    def unlimited_reservation(*_args, report, **_kwargs):
        report.update(limit=float("inf"))
        return True

    with patch.object(shared_steps, "_authority", return_value=authority), \
            patch.object(shared_steps, "_activate"), \
            patch("shared_capacity.reserve", side_effect=unlimited_reservation):
        assert shared_steps._verify(second_ctx, "pr", delay=False) is True

    log_path = tmp_path / "places.log"
    assert log_path.exists(), "the confirmed unlimited reservation should be logged"
    line = log_path.read_text().splitlines()[-1]
    assert "places not counted yet, limit no limit" in line, line


def test_closed_ci_wait_release_is_logged_when_reservation_response_is_lost(tmp_path):
    seed_place(tmp_path, "PR #1")
    resource = ResourceIdentity("o/r", ResourceKind.PR, 9)
    snapshot = NS(record=NS(resource=resource, generation="g", run_id="r"))
    authority = NS(verify=lambda *_args: True)
    ctx = NS(pc=pc(tmp_path), limits={"prs_at_once": 2, "max_open_prs": -1}, why="",
             shared=NS(pr_snapshot=snapshot, pr_number=9, handoff=False))

    def reserve(*_args, **kwargs):
        kwargs["report"].update(limit=2, holders=[], released=[("pr", 1)])
        raise OSError("response lost after capacity reservation")

    with patch.object(shared_steps, "_authority", return_value=authority), \
            patch("shared_capacity.reserve", side_effect=reserve):
        assert shared_steps._verify(ctx, "pr", delay=False) is None
    assert any("PR #1 | gave its place back" in line for line in lines(tmp_path))


def test_takeover_response_lost_is_unconfirmed(tmp_path):
    seed_place(tmp_path, "PR #4")
    current = NS(record=NS(generation="g", pending_effect=None, resource="resource"))
    committed = []

    def takeover(*_args, **_kwargs):
        committed.append(True)
        raise OSError("response lost after takeover")

    authority = NS(read=lambda _resource: current, takeover=takeover)
    ctx = NS(pc=pc(tmp_path), why="", shared=NS(
        selected={"kind": "pr", "number": 4}, stale_observation=NS(generation="g")))
    with patch.object(shared_steps, "_authority", return_value=authority), \
            patch.object(shared_steps, "_run_identity", return_value=("e", "r")), \
            patch.object(shared_steps, "_resource", return_value="resource"), \
            patch.object(shared_steps, "_can_restore_claim", return_value=True), \
            patch.object(shared_steps, "_kind", return_value="pr"), \
            patch.object(shared_steps, "_number", return_value=4):
        assert shared_steps.shared_recover(ctx, {}) == "unsafe_or_unavailable"
    assert committed
    assert any("PR #4 | place outcome unconfirmed" in line for line in lines(tmp_path))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
