"""A pr-chain.toml cannot run chains or the loop; migrate-config turns it into a configuration folder (#458)."""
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


def run(argv, env):
    return subprocess.run([sys.executable, "-B", *argv], env=env, capture_output=True, text=True, check=False, timeout=120)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        models = home / "old" / "models.json"
        models.parent.mkdir()
        stock = json.loads((ROOT / "chain" / "models.json").read_text(encoding="utf-8"))
        role = sorted(stock)[0]
        models.write_text(json.dumps({**stock, role: "carried-model"}), encoding="utf-8")
        old = home / "old" / "pr-chain.toml"
        old.write_text(TOML.format(checkout=home / "checkout", work=home / "work", models=models), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("KIT_", "PR_CHAIN_"))}
        env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), PR_CHAIN_CONFIG=str(old))

        for cmd in (["run", "1"], ["land", "1"], ["issue", "1"], ["scout"], ["resume"], ["auto"]):
            result = run([str(ROOT / "bin" / "pr-chain"), *cmd], env)
            assert result.returncode != 0, cmd
            assert "migrate-config" in result.stderr and "#458" in result.stderr, (cmd, result.stderr)
            assert not (home / "work").exists(), "a refused command must not create the work folder"
        result = run([str(ROOT / "bin" / "pr-chain-loop")], env)
        assert result.returncode == 2 and "migrate-config" in result.stdout, (result.returncode, result.stdout, result.stderr)

        cli = ["-c", "import sys; sys.path.insert(0, sys.argv.pop(1)); from pr_chain_kit.cli import main; main()", str(ROOT)]
        new = home / "new"
        result = run([*cli, "migrate-config", str(old), str(new)], env)
        assert result.returncode == 0, result.stderr
        assert "does not validate" not in result.stdout, result.stdout
        manifest = new / "config.json"
        carried = json.loads((new / "models.json").read_text(encoding="utf-8"))
        assert carried["role_models"][role] == "carried-model", "the old models file is carried over"
        settings = json.loads((new / "settings.json").read_text(encoding="utf-8"))
        assert settings["repo"]["slug"] == "fixture/example" and "models_file" not in settings["paths"]
        result = run([*cli, "validate-config", str(manifest)], env)
        assert result.returncode == 0 and "Valid" in result.stdout, (result.stdout, result.stderr)
        assert old.is_file(), "the old file is left in place"
    print("one mode: toml refused by chain commands and the loop; migrate-config writes a valid configuration: ok")


if __name__ == "__main__":
    main()
