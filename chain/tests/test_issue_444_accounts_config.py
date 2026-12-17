"""A scalar accounts setting reports a clear configuration error."""
import json
import os
import subprocess
import sys
from pathlib import Path

import fixture_config  # noqa: E402,I001

ROOT = Path(__file__).resolve().parents[2]


def main():
    config = Path(fixture_config.make())  # this test's private configuration folder: its config.json
    settings = config.with_name("settings.json")
    settings.write_text(json.dumps({**json.loads(settings.read_text(encoding="utf-8")), "accounts": "broken"}), encoding="utf-8")
    env = {**os.environ, "PR_CHAIN_CONFIG": str(config), "PYTHONPATH": str(ROOT / "chain")}
    result = subprocess.run(
        [sys.executable, "-B", "-c", "import config; config.configure_standalone()"],
        env=env, capture_output=True, text=True, check=False,
    )
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr == "pr-chain.toml [accounts] must be a table\n", result.stderr
    print("accounts config: non-table value rejected with a direct error: ok")


if __name__ == "__main__":
    main()
