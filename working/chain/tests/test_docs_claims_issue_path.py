"""README must explain the commands that start the issue path (#573)."""
import io
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

root = pathlib.Path(__file__).resolve().parents[2]
readme = (root / "README.md").read_text()
issues = re.search(r"^## Issues\n(.*?)(?=^## |\Z)", readme, re.DOTALL | re.MULTILINE)
assert issues is not None, "README must have an Issues section"
missing = [command for command in ("pr-chain auto", "pr-chain issue", "pr-chain scout")
           if command not in issues.group(1)]
assert not missing, f"README Issues section is missing commands: {missing}"


def test_issue_path_guard_rejects_removed_cli_subcommands():
    source = pathlib.Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp) / "repo"
        root.mkdir()
        archive = subprocess.check_output(["git", "-C", str(source), "archive", "HEAD"])
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            bundle.extractall(root, filter="data")
        shutil.copyfile(source / "chain/tests/test_docs_claims.py",
                        root / "chain/tests/test_docs_claims.py")
        cli_path = root / "bin/pr-chain"
        cli = cli_path.read_text()
        commands = 'for name in ("run", "auto", "land", "issue", "scout", "resume"):'
        assert commands in cli
        cli_path.write_text(cli.replace(
            commands,
            'for name in ("run", "auto", "land", "issue", "resume"):\n'
            '# migration note: sub.add_parser("scout") used to exist',
            1,
        ))

        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        result = subprocess.run(
            [sys.executable, "-B", str(root / "chain/tests/test_docs_claims.py")],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode != 0 and "README issue commands match CLI" in result.stdout, (
            "README still claims pr-chain scout after the CLI subcommand was removed:\n" + result.stdout
        )


if __name__ == "__main__":
    test_issue_path_guard_rejects_removed_cli_subcommands()
