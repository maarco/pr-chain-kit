"""Converting a pr-chain.toml keeps the operator's pricing override: rates.json beside the models file (#474)."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOML = '''[repo]
slug = "fixture/example"
checkout = "{checkout}"

[accounts]
authors = ["author", "merger"]
trusted = ["author"]
merger = "merger"
approver_of = {{ "merger" = "author" }}
checks = ["ci/tests"]

[paths]
work = "{work}"
models_file = "{models}"
'''
RATES = {"migration-probe": {"input": 1.5, "output": 6.0}}


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        models = home / "old" / "models.json"
        models.parent.mkdir()
        models.write_text((ROOT / "chain" / "models.json").read_text(encoding="utf-8"), encoding="utf-8")
        models.with_name("commands.json").write_text((ROOT / "chain" / "commands.json").read_text(encoding="utf-8"), encoding="utf-8")
        models.with_name("rates.json").write_text(json.dumps(RATES), encoding="utf-8")
        old = home / "old" / "pr-chain.toml"
        old.write_text(TOML.format(checkout=home / "checkout", work=home / "old" / "work", models=models))
        env = {**os.environ, "HOME": str(home), "PR_CHAIN_CONFIG": ""}
        result = subprocess.run([sys.executable, "-B", str(ROOT / "pr_chain_kit/cli.py"), "migrate-config", str(old), str(home / "new")],
                                env=env, capture_output=True, text=True, check=False, timeout=120)
        assert result.returncode == 0, (result.stdout, result.stderr)
        carried = home / "new" / "rates.json"  # the board reads the override from the configuration folder
        assert carried.is_file(), sorted(item.name for item in (home / "new").iterdir())
        assert json.loads(carried.read_text(encoding="utf-8")) == RATES
    print("the pricing override survives the conversion: ok")


if __name__ == "__main__":
    main()
