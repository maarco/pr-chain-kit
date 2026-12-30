"""Shared finalization errors must not turn an account pause into a PR retry (#810)."""
import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
shared_steps = importlib.import_module("shared_steps")


def _context(authority, pc, *, owner=None):
    owner = owner or SimpleNamespace(
        kind="pr", number=811, generation="g", run_id="r", resource=object(),
        authority=authority, supervisor=None,
    )
    return SimpleNamespace(
        pc=pc, pr=811, why="model command solo is out of usage",
        shared=SimpleNamespace(owner=owner), external_context={},
    )


def test_model_limit_authority_error_keeps_model_limit(monkeypatch):
    class Authority:
        def verify(self, *_args):
            raise OSError("shared state unavailable")

    monkeypatch.setattr(shared_steps, "_note_place", lambda *_args: None)
    monkeypatch.setattr(shared_steps, "_deactivate", lambda *_args: None)
    context = _context(Authority(), SimpleNamespace(DRY=False, log=lambda *_args: None))

    result = shared_steps.finish(context, "MODEL-LIMIT", {"group": "parked", "means": "quota"})

    assert result == "MODEL-LIMIT", f"shared verification failure changed MODEL-LIMIT into {result}"


def test_model_limit_checkpoint_error_keeps_model_limit(monkeypatch):
    latest = SimpleNamespace(record=SimpleNamespace(pending_effect=False))

    class Authority:
        def verify(self, *_args):
            return True

        def read(self, *_args):
            return latest

        def release(self, *_args, **_kwargs):
            return None

    monkeypatch.setattr(shared_steps, "_visibility", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(shared_steps, "_worker_is_active", lambda *_args: False)
    monkeypatch.setattr(shared_steps, "_final_parked_checkpoint", lambda *_args: SimpleNamespace(
        status="failed", detail="checkpoint unavailable"
    ))
    monkeypatch.setattr(shared_steps, "_note_place", lambda *_args: None)
    monkeypatch.setattr(shared_steps, "_deactivate", lambda *_args: None)
    pc = SimpleNamespace(
        DRY=False, log=lambda *_args: None,
        set_state=lambda *_args, **_kwargs: None,
    )
    context = _context(Authority(), pc)

    result = shared_steps.finish(context, "MODEL-LIMIT", {"group": "parked", "means": "quota"})

    assert result == "MODEL-LIMIT", f"checkpoint failure changed MODEL-LIMIT into {result}"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
