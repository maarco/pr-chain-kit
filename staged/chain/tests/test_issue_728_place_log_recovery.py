"""#728: a later transition can recover its count after state persistence fails."""

import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_giveback_recovers_known_count_after_state_write_failure(tmp_path):
    import place_log

    pc = NS(WORK=tmp_path, DRY=False, LIM={"prs_at_once": 2}, log=lambda _line: None)
    write_text = Path.write_text
    failed = False

    def fail_state_write_once(path, *args, **kwargs):
        nonlocal failed
        if path.name == "places-state.json.tmp" and not failed:
            failed = True
            raise OSError("injected state write failure")
        return write_text(path, *args, **kwargs)

    with patch.object(Path, "write_text", fail_state_write_once):
        place_log.note(
            pc,
            "pr",
            7,
            place_log.TOOK,
            "run started",
            report={"limit": 2, "holders": [("pr", 7, "being worked on")]},
        )
    place_log.note(pc, "pr", 7, place_log.GAVE_BACK, "run finished")

    lines = (tmp_path / "places.log").read_text().splitlines()
    assert len(lines) == 2, lines
    assert "places 0 of 2" in lines[-1], lines[-1]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
