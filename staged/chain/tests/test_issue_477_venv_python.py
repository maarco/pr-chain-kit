"""The first start of a pr-chain.toml install keeps repo.python as configured (#477)."""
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
        env = {k: v for k, v in os.environ.items() if not k.startswith(("KIT_", "PR_CHAIN_", "XDG_"))}
        env.update(HOME=str(home), PR_CHAIN_CONFIG=str(old))
        script = f"import sys; sys.path.insert(0, {str(ROOT / 'chain')!r}); import config; config.configure_standalone()"
        result = subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT, env=env,
                                capture_output=True, text=True, check=False, timeout=120)
        assert result.returncode == 0, (result.stdout, result.stderr)
        converted = json.loads((old.parent / "config" / "settings.json").read_text())["repo"]["python"]
        assert converted == str(venv_python), converted
    print("a venv interpreter symlink survives first-start conversion: ok")


if __name__ == "__main__":
    main()
