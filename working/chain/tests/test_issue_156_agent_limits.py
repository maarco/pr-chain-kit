"""Agent timeout and advisory call budgets must not silently become unlimited."""
import fixture_config  # noqa: E402,I001
import json
import math
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
config = __import__("config")

# The public CLI must reject invalid environment overrides before running a command.
env = dict(os.environ, PR_CHAIN_CONFIG=fixture_config.path(), CHAIN_AGENT_TIMEOUT="-2")
result = subprocess.run([sys.executable, "-B", str(ROOT / "bin/pr-chain"), "models"], env=env, text=True, capture_output=True, check=False)
assert result.returncode != 0 and "CHAIN_AGENT_TIMEOUT" in result.stderr, (result.returncode, result.stderr)

for value in (-1, 0, 2):
    assert config.agent_limit(value, "test") == value
for value in (-2, -0.5, math.inf, math.nan, True, "-1", 10**1000):
    try:
        config.agent_limit(value, "test")
    except SystemExit as exc:
        assert "test" in str(exc)
    else:
        raise AssertionError(f"accepted {value!r}")

assert config.agent_timeout(-1, None) is None
assert config.agent_timeout(0, None) == 0
assert config.agent_timeout(2, None) == 120
assert config.agent_timeout(2, "-1") is None
assert config.agent_timeout(2, "0") == 0
assert config.agent_timeout(2, "2") == 2
for value in ("-2", "-0.5", "nan", "inf", "bad"):
    try:
        config.agent_timeout(2, value)
    except SystemExit as exc:
        assert "CHAIN_AGENT_TIMEOUT" in str(exc)
    else:
        raise AssertionError(f"accepted override {value!r}")

# Exercise actual flow loading for both settings, including TOML overrides.
with tempfile.TemporaryDirectory() as tmp:
    original_path, original_limits = config.FLOW_FILE, config.CFG.limits
    config.FLOW_FILE = pathlib.Path(tmp) / "flow.json"
    flow = json.loads(original_path.read_text())
    try:
        for field in ("timeout", "calls"):
            for value in (-1, 0, 2, -2):
                flow["limits"]["agent_timeout_minutes"]["value"] = 60
                flow["agent_calls"]["review"] = 10
                config.CFG.limits = {"agent_timeout_minutes": value} if field == "timeout" else {}
                if field == "calls":
                    flow["agent_calls"]["review"] = value
                config.FLOW_FILE.write_text(json.dumps(flow))
                try:
                    config.load_flow()
                except SystemExit:
                    assert value == -2
                else:
                    assert value != -2
    finally:
        config.FLOW_FILE, config.CFG.limits = original_path, original_limits

print("agent limit checks passed")
