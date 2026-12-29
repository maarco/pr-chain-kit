"""#728: concurrent place transitions must not disappear behind the file lock."""

import fcntl
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shared_steps
from shared_authority import ClaimLifecycle


def test_distinct_concurrent_place_changes_both_get_lines(tmp_path, monkeypatch):
    pc = NS(
        WORK=tmp_path,
        DRY=False,
        LIM={"prs_at_once": 4},
        REPO="o/r",
        RESUME_OWNED={"WAITING-CI"},
        CFG=NS(land_mode="pr", branch="main"),
        is_our_author=lambda _login: True,
        exclusion=lambda _number, _head: "manually excluded",
        log=lambda _line: None,
    )
    authority = NS(read=lambda _resource: NS(record=NS(lifecycle=ClaimLifecycle.WAITING)))
    contexts = [
        NS(
            pc=pc,
            external_context={"number": number},
            external_entry="resume",
            shared=NS(),
        )
        for number in (1, 2)
    ]
    barrier = threading.Barrier(3)
    results = []

    def scan(ctx):
        barrier.wait()
        results.append(shared_steps.remote_resume_candidates(ctx))

    lock_path = tmp_path / "places.lock"
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with monkeypatch.context() as patches:
            patches.setattr(shared_steps, "_authority", lambda _ctx: authority)
            patches.setattr(
                shared_steps,
                "_open_prs",
                lambda ctx: [
                    {
                        "number": ctx.external_context["number"],
                        "author": {"login": "chain-bot"},
                        "baseRefName": "main",
                        "headRefName": "topic",
                    }
                ],
            )
            threads = [threading.Thread(target=scan, args=(ctx,)) for ctx in contexts]
            for thread in threads:
                thread.start()
            barrier.wait()
            time.sleep(0.3)
            fcntl.flock(lock, fcntl.LOCK_UN)
            for thread in threads:
                thread.join(2)
                assert not thread.is_alive(), "resume scan stayed blocked on the place log lock"

    assert results == [[], []]
    log_path = tmp_path / "places.log"
    lines = log_path.read_text().splitlines() if log_path.exists() else []
    assert len(lines) == 2, lines
    assert {"PR #1", "PR #2"} == {line.split(" | ", 2)[1] for line in lines}


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
