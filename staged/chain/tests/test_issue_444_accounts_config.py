"""A scalar accounts setting reports a clear configuration error."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "config.toml"
        path.write_text('accounts = "broken"\n', encoding="utf-8")
        env = {**os.environ, "PR_CHAIN_CONFIG": str(path), "PYTHONPATH": str(ROOT / "chain")}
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
