"""A merge check timeout is reported as a failed check."""
import fixture_config  # noqa: I001

import json
import os
import pathlib
import subprocess
import sys
import tomllib


def test_merge_check_timeout(tmp_path):
    kit = pathlib.Path(__file__).resolve().parents[2]
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "HOME": str(tmp_path)}
    up, seed, train = (tmp_path / name for name in ("up.git", "seed", "train"))

    def run(*args, cwd=None):
        return subprocess.run(args, cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()

    def git(*args):
        return run("git", *args, cwd=seed)

    run("git", "init", "-q", "--bare", "-b", "main", str(up))
    run("git", "clone", "-q", str(up), str(seed))
    git("checkout", "-q", "-b", "main")
    (seed / "README.md").write_text("base\n")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("push", "-q", "origin", "main")
    (seed / "change.py").write_text("value = 1\n")
    git("add", "-A")
    git("commit", "-q", "-m", "change")
    git("push", "-q", "origin", "HEAD:refs/heads/issue-379")
    head = git("rev-parse", "HEAD")
    run("git", "clone", "-q", str(up), str(train))

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text('#!/bin/sh\ncat "$GH_STUB"\n')
    gh.chmod(0o755)
    stub = tmp_path / "pr.json"
    stub.write_text(json.dumps({"headRefName": "issue-379", "headRefOid": head, "state": "OPEN",
                                "baseRefName": "main", "closingIssuesReferences": []}))
    settings = tomllib.loads(f'''
[repo]
slug = "o/r"
default_branch = "main"
checkout = "{train}"
import_guard = ""
[changelog]
forbidden = ["CHANGELOG.md"]
fragment_dir = ""
[[merge_checks]]
name = "slow-check"
match = ["*.py"]
cmd = ["sleep", "5"]
timeout = 1
''')
    result = subprocess.run(
        [sys.executable, "-B", str(kit / "agent-kit/land/fold.py"), "379"],
        env={**env, "PATH": f"{bin_dir}:{os.environ['PATH']}", "GH_STUB": str(stub),
             "PR_CHAIN_CONFIG": fixture_config.make(settings), "KIT_TRAIN": str(train), "KIT_REPO": "o/r",
             "KIT_PYTHON": sys.executable}, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 3, result.stdout + result.stderr
    assert "slow-check: timed out after 1 s" in result.stdout
    assert "TimeoutExpired" not in result.stderr
