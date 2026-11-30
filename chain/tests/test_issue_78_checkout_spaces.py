"""Issue #78: clone remedies keep checkout paths with spaces intact."""
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_init_clone_remedy_preserves_checkout_path_with_spaces():
    with tempfile.TemporaryDirectory() as tmp:
        home = pathlib.Path(tmp) / "home"
        home.mkdir()
        env = os.environ.copy()
        env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                   PATH="", PYTHONPATH=str(ROOT))
        result = subprocess.run(
            [sys.executable, "-B", "-m", "pr_chain_kit.cli", "init", "--dry-run"],
            check=False,
            input="owner/project\n~/src/my project\nalice\nreview-bot\nci/tests\n",
            text=True,
            capture_output=True,
            env=env,
        )

    assert result.returncode == 0, result.stderr
    line = next(line for line in result.stdout.splitlines()
                if line.startswith("missing:") and "local checkout" in line)
    command = line.split("git clone ", 1)[1].removesuffix(")")
    parsed = subprocess.run(
        ["/bin/bash", "-lc", "set -- " + command + '; printf \'<%s>\\n\' "$@"'],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    expected = [
        "<https://github.com/owner/project.git>",
        f"<{home}/src/my project>",
    ]
    assert parsed.stdout.splitlines() == expected, (line, parsed.stdout)
    print("issue 78 spaced checkout clone remedy: ok")


test_init_clone_remedy_preserves_checkout_path_with_spaces()
