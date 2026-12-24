"""Daily token budgets accept only the documented unlimited sentinel."""
import fixture_config  # noqa: E402,I001
import math
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
config = __import__("config")


def use_settings(settings):
    os.environ["PR_CHAIN_CONFIG"] = fixture_config.make(settings)
    config.configure_standalone()

with tempfile.TemporaryDirectory() as tmp:
    for value in (-2, -0.5, float("inf"), float("nan"), True, "-1"):
        use_settings({"limits": {"daily_token_cap": value}})
        try:
            config.load_flow()
        except SystemExit as exc:
            assert "daily_token_cap" in str(exc), str(exc)
        else:
            raise AssertionError(f"daily_token_cap accepted invalid value {value!r}")

    for value in (-1, 0, 100, 1.5):
        use_settings({"limits": {"daily_token_cap": value}})
        actual = config.load_flow()["limits"]["daily_token_cap"]["value"]
        assert actual == value
        assert (math.inf if actual < 0 else actual) == (math.inf if value == -1 else value)

    use_settings({})
    assert config.load_flow()["limits"]["daily_token_cap"]["value"] == -1

print("daily token cap validation: PASS")
