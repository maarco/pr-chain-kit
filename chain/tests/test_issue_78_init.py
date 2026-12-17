"""Issue #78: init explains prerequisites, supports a no-write preview, and seeds safe defaults."""
import atexit
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = pathlib.Path(__file__).resolve().parents[2]


def run_init(args=(), answers=(), path=""):
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="issue78-init-"))
    atexit.register(shutil.rmtree, tmp, True)
    home = tmp / "home"
    home.mkdir()
    if path == "stubs":
        (home / "src" / "project").mkdir(parents=True)
        tools = tmp / "tools"
        tools.mkdir()
        for name in ("git", "gh", "codex"):
            tool = tools / name
            tool.write_text("#!/bin/sh\nexit 0\n")
            tool.chmod(0o755)
        path = str(tools)
    env = os.environ.copy()
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), PATH=path,
               PYTHONPATH=str(ROOT))
    result = subprocess.run([sys.executable, "-B", "-m", "pr_chain_kit.cli", "init", *args],
                            check=False, input="\n".join(answers) + "\n", text=True, capture_output=True, env=env)
    cfg_dir = home / ".config" / "pr-chain"
    return result, cfg_dir


# A dry run must be usable from a clean machine and name fixes for every missing prerequisite.
answers = ("owner/project", "~/src/project", "alice", "review-bot", "ci/tests")
result, cfg_dir = run_init(("--dry-run",), answers, path="")
assert result.returncode != 0, f"missing prerequisites returned {result.returncode}"
for requirement, remedy in (("git", "install Git"), ("gh", "install gh"),
                            ("claude or codex", "install an agent CLI"),
                            ("checkout", "git clone")):
    assert requirement.lower() in result.stdout.lower(), result.stdout
    assert remedy.lower() in result.stdout.lower(), result.stdout
assert "dry run" in result.stdout.lower(), result.stdout
assert "Python 3.14+" in result.stdout, result.stdout
assert "git clone https://github.com/owner/project.git ~/src/project" in result.stdout, result.stdout
assert not cfg_dir.exists(), "dry run wrote configuration files"

# The normal path writes the interview answers and bounded defaults, with sandboxing enabled.
result, cfg_dir = run_init((), answers, path="stubs")
assert result.returncode == 0, result.stderr
assert not (cfg_dir / "pr-chain.toml").exists(), "init writes one configuration folder, never a pr-chain.toml (#458)"
config = json.loads((cfg_dir / "config" / "settings.json").read_text())
assert config["limits"]["daily_token_cap"] == 500000, config
assert config["agent"]["require_sandbox"] is True, config
assert config["repo"]["slug"] == "owner/project", config

# Matrix job names can contain commas. Pasting GitHub's JSON array must preserve
# each name in either installation format, including when the wizard seeds an empty list.
matrix = ["package", "tests (ubuntu-latest, 3.11)", "tests (macos-latest, 3.13)"]
for check_input, expected in ((json.dumps(matrix), matrix), ("package, ci/tests", ["package", "ci/tests"]),
                              ("json:" + json.dumps(matrix), matrix), ("[]", [])):
    check_answers = (*answers[:-1], check_input)
    result, cfg_dir = run_init((), check_answers, path="stubs")
    assert result.returncode == 0, result.stderr
    assert json.loads((cfg_dir / "config" / "settings.json").read_text())["accounts"]["checks"] == expected
    with tempfile.TemporaryDirectory() as tmp:
        destination = pathlib.Path(tmp) / "shared"
        result, _ = run_init(("--shared", str(destination)), check_answers, path="stubs")
        assert result.returncode == 0, result.stderr
        assert json.loads((destination / "settings.json").read_text())["accounts"]["checks"] == expected

for invalid in ('["unfinished"', '["package", 2]'):
    result, cfg_dir = run_init((), (*answers[:-1], invalid), path="stubs")
    assert result.returncode != 0 and "JSON array of" in result.stderr, result.stderr
    assert not cfg_dir.exists()

# Missing prerequisites must be reported before normal setup writes configuration.
result, cfg_dir = run_init((), answers, path="")
assert result.returncode != 0, f"missing prerequisites returned {result.returncode}"
assert "missing:" in result.stdout, result.stdout
assert not cfg_dir.exists(), "init wrote configuration despite missing prerequisites"

# A missing checkout alone also prevents setup, even when every tool is available.
missing_checkout = ("owner/project", "/definitely/missing", "alice", "review-bot", "ci/tests")
for args in ((), ("--dry-run",)):
    result, cfg_dir = run_init(args, missing_checkout, path="stubs")
    assert result.returncode != 0, f"missing checkout returned {result.returncode}"
    assert "local checkout" in result.stdout, result.stdout
    assert not cfg_dir.exists(), "init wrote configuration despite a missing checkout"
print("issue 78 init checks, dry run, and defaults: ok")
