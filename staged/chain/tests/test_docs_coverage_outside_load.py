"""The docs gate must catch config keys read outside Cfg.load()."""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_docs_gate_tracks_config_keys_outside_load():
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
            'hours = updates.get("check_interval_hours", 6)',
            'hours = updates.get("undocumented_outside_load", '
            'updates.get("check_interval_hours", 6))',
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
        assert result.returncode == 1 and "undocumented_outside_load" in result.stdout, (
            result.stdout + result.stderr
        )


if __name__ == "__main__":
    test_docs_gate_tracks_config_keys_outside_load()
