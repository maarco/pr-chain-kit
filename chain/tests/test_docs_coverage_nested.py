"""The docs gate must catch new keys read from nested sandbox profiles."""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile


ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_docs_gate_tracks_nested_sandbox_profile_keys():
    with tempfile.TemporaryDirectory(dir=ROOT) as temp_dir:
        fixture = pathlib.Path(temp_dir)
        files = (
            "README.md",
            "bin/pr-chain",
            "chain/config.py",
            "chain/tests/test_docs_coverage.py",
            "docs/OPERATOR.md",
            "pr_chain_kit/cli.py",
        )
        for relative in files:
            source = ROOT / relative
            destination = fixture / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)

        config_path = fixture / "chain/config.py"
        config = config_path.read_text()
        config = config.replace(
            '"permission_mode", "backend"}',
            '"permission_mode", "backend", "undocumented_probe"}',
            1,
        )
        config = config.replace(
            'backend = values.get("backend", "auto")',
            'backend = values.get("backend", "auto")\n'
            '        probe = values.get("undocumented_probe", "auto")',
            1,
        )
        config_path.write_text(config)

        result = subprocess.run(
            [sys.executable, "-B", str(fixture / "chain/tests/test_docs_coverage.py")],
            cwd=fixture,
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 1, result.stdout + result.stderr
        assert "undocumented_probe" in result.stdout, result.stdout + result.stderr
        assert "FAIL every config key is documented" in result.stdout, result.stdout


if __name__ == "__main__":
    test_docs_gate_tracks_nested_sandbox_profile_keys()
