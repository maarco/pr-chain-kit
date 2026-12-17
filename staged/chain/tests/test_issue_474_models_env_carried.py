"""A legacy model-file environment override survives conversion to a shared config (#474)."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        old = home / "pr-chain.toml"
        old.write_text('[repo]\nslug = "fixture/example"\n')
        models = home / "operator-models.json"
        models.write_text(json.dumps({"review": "operator-review"}))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("KIT_", "PR_CHAIN_", "XDG_"))}
        env.update(HOME=tmp, PR_CHAIN_CONFIG="", PR_CHAIN_MODELS_FILE=str(models))
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "pr_chain_kit/cli.py"), "migrate-config", str(old), str(home / "new")],
            cwd=ROOT, env=env, capture_output=True, text=True, check=False, timeout=120,
        )
        assert result.returncode == 0, (result.stdout, result.stderr)
        converted = json.loads((home / "new" / "models.json").read_text())
        assert converted["role_models"]["review"] == "operator-review", converted["role_models"]
    print("the configured PR_CHAIN_MODELS_FILE model survives conversion: ok")


if __name__ == "__main__":
    main()
