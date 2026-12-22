"""Shell wrappers cannot bypass provider spend-cap validation."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import compare_runs

try:
    compare_runs._spend_capped_command(
        'sh -c "c=codex; $c exec -m mock <brief.md>; echo claude"', 0.75)
except ValueError as exc:
    assert "direct Claude" in str(exc)
else:
    raise AssertionError("shell-wrapped Codex command accepted without an enforceable spend cap")
print("PASS")
