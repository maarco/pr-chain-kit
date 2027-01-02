"""#728: a later place transition recovers the count from the durable log."""

import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps
from shared_authority import ResourceIdentity, ResourceKind


def test_release_recovers_count_after_a_confirmed_take_missed_the_sidecar(tmp_path):
    pc = NS(
        WORK=tmp_path,
        DRY=False,
        LIM={"prs_at_once": 2},
        RETRYABLE=(),
        log=lambda _line: None,
        set_state=lambda *_args, **_kwargs: None,
        ledger=lambda **_kwargs: None,
    )
    # PR #7's take line was durable, but its sidecar write failed. The sidecar
    # still reflects the earlier state in which only PR #8 held a place.
    (tmp_path / "places.log").write_text(
        "2026-01-01 00:00:00 | PR #8 | took a place | started | places 1 of 2\n"
        "2026-01-01 00:00:01 | PR #7 | took a place | started | places 2 of 2\n"
    )
    (tmp_path / "places-state.json").write_text(
        '{"last":{"PR #8":["took a place","started"]},'
        '"held":{"PR #8":"being worked on"},"limit":2}'
    )
    resource = ResourceIdentity("o/r", ResourceKind.PR, 8)
    owner = NS(
        kind="pr",
        number=8,
        resource=resource,
        generation="g8",
        run_id="run8",
        stopped=False,
        supervisor=None,
        authority=NS(verify=lambda *_args: True, release=lambda *_args, **_kwargs: None),
    )
    ctx = NS(
        pc=pc,
        why="",
        node="end",
        shared=NS(owner=owner, config={"github": {}}),
    )

    with patch.object(shared_steps, "_visibility", return_value=True), patch.object(
        shared_steps, "_deactivate"
    ):
        assert shared_steps.finish(ctx, "MERGED", {"group": "done"}) == "MERGED"

    lines = (tmp_path / "places.log").read_text().splitlines()
    assert len(lines) == 3, lines
    assert "PR #8 | gave its place back" in lines[-1], lines[-1]
    assert "places 1 of 2" in lines[-1], lines[-1]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
