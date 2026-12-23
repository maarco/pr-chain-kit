"""Documentation claim checks must ignore inert source and invisible README text."""
import io
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


def _gate_after_source_edit(edit):
    source = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        archive = subprocess.check_output(["git", "-C", str(source), "archive", "HEAD"])
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            bundle.extractall(root, filter="data")

        shutil.copyfile(source / "chain/tests/test_docs_claims.py",
                        root / "chain/tests/test_docs_claims.py")
        edit(root)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        return subprocess.run(
            [sys.executable, "-B", str(root / "chain/tests/test_docs_claims.py")],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )


def test_commented_sandbox_backend_does_not_count_as_active():
    def edit(root):
        cli_path = root / "bin/pr-chain"
        cli = cli_path.read_text()
        active = '"linux-bwrap-ro-bind-v1" if shutil.which("bwrap") else "post-run-clean-check-v1"'
        decoy = ('# "linux-bwrap-ro-bind-v1" if shutil.which("bwrap") else\n'
                 '                    "post-run-clean-check-v1"')
        assert active in cli
        cli_path.write_text(cli.replace(active, decoy, 1))

    result = _gate_after_source_edit(edit)
    assert result.returncode != 0 and "README sandbox backends match READ_ONLY_POLICY" in result.stdout, (
        "README still claims bwrap after its active policy branch was removed:\n" + result.stdout
    )


def test_dead_cli_parser_registration_does_not_count_as_supported():
    def edit(root):
        cli_path = root / "bin/pr-chain"
        cli = cli_path.read_text()
        active = 'for name in ("run", "auto", "land", "issue", "scout", "resume"):'
        assert active in cli
        cli = cli.replace(active, 'for name in ("run", "auto", "land", "issue", "resume"):')
        marker = '    sub.add_parser("status")'
        assert marker in cli
        cli = cli.replace(marker, '    if False:\n        sub.add_parser("scout")\n' + marker, 1)
        cli_path.write_text(cli)

    result = _gate_after_source_edit(edit)
    assert result.returncode != 0 and "README issue commands match CLI" in result.stdout, (
        "README still claims scout after the active parser loop stopped registering it:\n" + result.stdout
    )


def test_hidden_model_command_does_not_count_as_readme_documentation():
    def edit(root):
        models = json.loads((root / "chain/models.json").read_text())
        configured = {command.removeprefix("cmd:") for command in models.values()}
        readme_path = root / "README.md"
        readme = readme_path.read_text()
        command = next(iter(configured))
        visible = f"`{command}`"
        assert visible in readme
        readme_path.write_text(readme.replace(visible, f"<!-- {visible} -->", 1))

    result = _gate_after_source_edit(edit)
    assert result.returncode != 0 and "README model commands match models.json" in result.stdout, (
        "README hides its configured model command in an HTML comment:\n" + result.stdout
    )


def test_unconditional_sandbox_fallback_return_does_not_count_as_enforced():
    def edit(root):
        cli_path = root / "bin/pr-chain"
        cli = cli_path.read_text()
        guarded_return = "        if not CFG.require_sandbox:\n"
        assert cli.count(guarded_return) == 1
        cli_path.write_text(cli.replace(guarded_return, "        return cmd\n" + guarded_return, 1))

    result = _gate_after_source_edit(edit)
    assert result.returncode != 0 and "found source require_sandbox fallback behavior" in result.stdout, (
        "docs gate accepted a no-backend path that returns unsandboxed with require_sandbox enabled:\n"
        + result.stdout
    )


if __name__ == "__main__":
    test_commented_sandbox_backend_does_not_count_as_active()
    test_dead_cli_parser_registration_does_not_count_as_supported()
    test_hidden_model_command_does_not_count_as_readme_documentation()
    test_unconditional_sandbox_fallback_return_does_not_count_as_enforced()
