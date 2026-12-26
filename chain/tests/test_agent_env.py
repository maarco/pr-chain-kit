"""Stage-agent environment checks run in a child so pytest collection stays isolated."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCENARIO = ROOT / "chain/tests/agent_env_scenario.py"


def test_agent_env_scenario_runs_in_isolation():
    result = subprocess.run(
        [sys.executable, "-B", str(SCENARIO)],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().endswith("PASS"), result.stdout


if __name__ == "__main__":
    test_agent_env_scenario_runs_in_isolation()
