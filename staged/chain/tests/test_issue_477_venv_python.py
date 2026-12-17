"""Converting a pr-chain.toml keeps repo.python as configured: a venv interpreter is a symlink (#477)."""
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
python = "{python}"

[accounts]
authors = ["author", "merger"]
trusted = ["author"]
merger = "merger"
approver_of = {{ "merger" = "author" }}
checks = ["ci/tests"]

[paths]
work = "{work}"
'''


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        venv_python = home / "venv" / "bin" / "python"
        venv_python.parent.mkdir(parents=True)
        venv_python.symlink_to(Path(sys.executable).resolve())
        old = home / "old" / "pr-chain.toml"
        old.parent.mkdir()
        old.write_text(TOML.format(checkout=home / "checkout", python=venv_python, work=home / "old" / "work"))
        env = {**os.environ, "HOME": str(home), "PR_CHAIN_CONFIG": ""}
        result = subprocess.run([sys.executable, "-B", str(ROOT / "pr_chain_kit/cli.py"), "migrate-config", str(old), str(home / "new")],
                                env=env, capture_output=True, text=True, check=False, timeout=120)
        assert result.returncode == 0, (result.stdout, result.stderr)
        converted = json.loads((home / "new" / "settings.json").read_text())["repo"]["python"]
        assert converted == str(venv_python), converted
    print("a virtual environment interpreter survives the conversion: ok")


if __name__ == "__main__":
    main()
