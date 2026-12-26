"""#728: concurrent place transitions must not disappear behind the file lock."""

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import place_log


def test_distinct_concurrent_place_changes_both_get_lines(tmp_path, monkeypatch):
    pc = NS(WORK=tmp_path, DRY=False, LIM={"prs_at_once": 4}, log=lambda _line: None)
    entered = threading.Event()
    release = threading.Event()
    original = place_log._write

    def slow_first(*args, **kwargs):
        if args[1] == "PR #1":
            entered.set()
            release.wait(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(place_log, "_write", slow_first)
    first = threading.Thread(target=place_log.note, args=(pc, "pr", 1, place_log.TOOK, "started"))
    second = threading.Thread(target=place_log.note, args=(pc, "pr", 2, place_log.TOOK, "started"))
    first.start()
    assert entered.wait(1)
    second.start()
    time.sleep(0.3)
    release.set()
    first.join()
    second.join()

    lines = (tmp_path / "places.log").read_text().splitlines()
    assert len(lines) == 2, lines


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
