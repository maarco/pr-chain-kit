"""The documented stage command must match the shipped model mapping (#573)."""
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile


def test_wrong_readme_model_command_fails_docs_gate():
    source = pathlib.Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp) / "repo"
        names = (
            "README.md",
            "docs/OPERATOR.md",
            "chain/config.py",
            "chain/models.json",
            "chain/commands.json",
            "chain/tests/test_docs_claims.py",
            "bin/pr-chain",
            "pr_chain_kit/cli.py",
        )
        for name in names:
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, dest)

        models = json.loads((root / "chain/models.json").read_text())
        commands = json.loads((root / "chain/commands.json").read_text())
        configured = {command.removeprefix("cmd:") for command in models.values()}
        alternative = next((name for name in sorted(commands) if name not in configured), None)
        assert configured and alternative

        readme_path = root / "README.md"
        readme = readme_path.read_text()
        claim = re.search(r"`models\.json` runs every stage.*?To use", readme, re.DOTALL)
        assert claim and any(f"`{name}`" in claim.group() for name in configured)
        for name in configured:
            readme = readme.replace(f"`{name}`", f"`{alternative}`", 1)
        readme_path.write_text(readme)

        layout = re.search(r"^## Layout\n\n```\n(.*?)\n```", readme, re.DOTALL | re.MULTILINE)
        assert layout is not None
        for path in re.findall(r"^(\S+)\s{2,}", layout.group(1), re.MULTILINE):
            target = root / path
            if path.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                (target / ".probe").write_text("tracked")
            elif not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("tracked")

        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        result = subprocess.run(
            [sys.executable, "-B", str(root / "chain/tests/test_docs_claims.py")],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode != 0 and "README model commands match models.json" in result.stdout, (
            "docs gate accepted a wrong README model command:\n" + result.stdout
        )


if __name__ == "__main__":
    test_wrong_readme_model_command_fails_docs_gate()
