"""The update test must ignore an older configuration in the host home."""
import importlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import tomllib

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
shared_config = importlib.import_module("shared_config")


def main():
    with tempfile.TemporaryDirectory(prefix="pr-chain-invalid-host-") as home:
        config_dir = pathlib.Path(home) / ".config" / "pr-chain" / "config"
        settings = tomllib.loads((ROOT / "pr-chain.toml").read_text(encoding="utf-8"))
        shared_config.create_manifest(config_dir, ROOT, settings)
        workflow_path = config_dir / "workflow.json"
        workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
        for name in ("fix", "ui_fix", "land_fix", "redesign"):
            del workflow["nodes"][name]["next"]["machine_failure"]
        workflow_path.write_text(json.dumps(workflow, indent=2) + "\n", encoding="utf-8")

        env = {key: value for key, value in os.environ.items() if not key.startswith("PR_CHAIN_")}
        env["HOME"] = home
        env.pop("XDG_CONFIG_HOME", None)
        result = subprocess.run(
            [sys.executable, str(ROOT / "chain" / "tests" / "test_updates.py")],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    print("updates: ignores invalid host config: ok")


if __name__ == "__main__":
    main()
