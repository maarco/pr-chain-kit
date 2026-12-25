"""require_sandbox accepts booleans only."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config


def load(settings):
    cfg = config.Cfg()
    cfg.load(settings, env={}, near=Path("/tmp"), fallback=Path("/tmp"))
    return cfg.require_sandbox


assert load({}) is True
assert load({"agent": {"require_sandbox": True}}) is True
assert load({"agent": {"require_sandbox": False}}) is False

for invalid in (0, 1, "false", None, [], {}):
    try:
        load({"agent": {"require_sandbox": invalid}})
    except SystemExit as exc:
        assert str(exc) == "settings [agent].require_sandbox must be a boolean"
    else:
        raise AssertionError(f"invalid require_sandbox accepted: {invalid!r}")

print("require_sandbox configuration: booleans accepted, other types rejected: PASS")
