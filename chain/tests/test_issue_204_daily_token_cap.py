"""Daily token budgets accept only the documented unlimited sentinel."""
import math
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
config = __import__("config")

with tempfile.TemporaryDirectory() as tmp:
    for value in (-2, -0.5, float("inf"), float("nan"), True, "-1"):
        config.configure({"limits": {"daily_token_cap": value}}, tmp)
        try:
            config.load_flow()
        except SystemExit as exc:
            assert "daily_token_cap" in str(exc), str(exc)
        else:
            raise AssertionError(f"daily_token_cap accepted invalid value {value!r}")

    for value in (-1, 0, 100, 1.5):
        config.configure({"limits": {"daily_token_cap": value}}, tmp)
        actual = config.load_flow()["limits"]["daily_token_cap"]["value"]
        assert actual == value
        assert (math.inf if actual < 0 else actual) == (math.inf if value == -1 else value)

    config.configure({}, tmp)
    assert config.load_flow()["limits"]["daily_token_cap"]["value"] == -1

print("daily token cap validation: PASS")
