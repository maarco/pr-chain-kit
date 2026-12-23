"""Malformed repo sections report a configuration error."""
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
config = importlib.import_module("config")


def main():
    cfg = config.Cfg()
    for value in ("hello", 0, False, [], None):
        try:
            cfg.load({"repo": value}, env={}, near=ROOT, fallback=ROOT)
        except SystemExit as exc:
            assert str(exc) == "settings [repo] must be a table"
        else:
            raise AssertionError(f"accepted invalid repo value: {value!r}")

    settings = json.loads(Path(__file__).with_name("test-settings.json").read_text(encoding="utf-8"))
    settings["repo"] = []
    env = {**os.environ, "PR_CHAIN_CONFIG": fixture_config.make(settings), "PYTHONPATH": str(ROOT / "chain")}
    result = subprocess.run(
        [sys.executable, "-B", "-c", "import config; config.configure_standalone()"],
        env=env, capture_output=True, text=True, check=False,
    )
    assert result.returncode != 0
    assert result.stderr == "settings [repo] must be a table\n", result.stderr
    print("repo config: malformed values rejected without traceback: ok")


if __name__ == "__main__":
    main()
