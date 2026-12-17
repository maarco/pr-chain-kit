"""Fold checks inherit a filtered child environment while retaining configured values."""
import fixture_config  # noqa: E402,I001
import atexit
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import tomllib

kit = pathlib.Path(__file__).resolve().parents[2]
tmp = pathlib.Path(tempfile.mkdtemp(prefix="fold-env--prc"))
atexit.register(shutil.rmtree, tmp, True)
env = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
    "HOME": str(tmp),
}
up, seed, train = tmp / "up.git", tmp / "seed", tmp / "train"


def git(*args, cwd=seed):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(up)], check=True)
subprocess.run(["git", "clone", "-q", str(up), str(seed)], check=True, capture_output=True, env=env)
git("checkout", "-q", "-b", "main")
(seed / "README.md").write_text("base\n")
git("add", "-A")
git("commit", "-q", "-m", "base")
git("push", "-q", "origin", "main")
(seed / "src").mkdir()
(seed / "src" / "change.py").write_text("value = 1\n")
git("add", "-A")
git("commit", "-q", "-m", "change")
git("push", "-q", "origin", "HEAD:refs/heads/issue-2")
head = git("rev-parse", "HEAD")
subprocess.run(["git", "clone", "-q", str(up), str(train)], check=True, capture_output=True, env=env)

(tmp / "bin").mkdir()
gh = tmp / "bin" / "gh"
gh.write_text("#!/bin/sh\ncat \"$GH_STUB\"\n")
gh.chmod(0o755)
stub = tmp / "pr.json"
stub.write_text(json.dumps({
    "headRefName": "issue-2", "headRefOid": head, "state": "OPEN", "baseRefName": "main",
    "closingIssuesReferences": [],
}))
observed = tmp / "check-env.json"
settings = tomllib.loads(f'''
[repo]
slug = "o/r"
default_branch = "main"
checkout = "{train}"
import_guard = ""
[changelog]
forbidden = ["CHANGELOG.md"]
fragment_dir = ""
[agent]
env = {{ FOLD_AGENT_VALUE = "kept" }}
[[merge_checks]]
name = "capture-env"
match = ["*.py"]
cmd = ["python", "-c", "import json,os,pathlib; pathlib.Path('{observed}').write_text(json.dumps(dict(os.environ)))"]
''')

run_env = {
    **env,
    "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}",
    "GH_STUB": str(stub),
    "PR_CHAIN_CONFIG": fixture_config.make(settings),
    "KIT_TRAIN": str(train),
    "KIT_REPO": "o/r",
    "KIT_PYTHON": sys.executable,
    "GH_TOKEN": "gh-secret",
    "GITHUB_TOKEN": "github-secret",
    "KIT_CHECKS": 'json:[{"unexpected":"check"}]',
    "PR_CHAIN_CONFIG_SENTINEL": "config-secret",
}
result = subprocess.run(
    [sys.executable, "-B", str(kit / "agent-kit/land/fold.py"), "2"],
    env=run_env,
    capture_output=True,
    text=True,
)
assert result.returncode == 0, result.stdout + result.stderr
check_env = json.loads(observed.read_text())
for key in ("GH_TOKEN", "GITHUB_TOKEN", "KIT_CHECKS", "PR_CHAIN_CONFIG", "PR_CHAIN_CONFIG_SENTINEL"):
    assert key not in check_env, f"{key} leaked into merge check environment"
assert str(train) in check_env["PYTHONPATH"], check_env.get("PYTHONPATH")
assert check_env["FOLD_AGENT_VALUE"] == "kept", check_env.get("FOLD_AGENT_VALUE")
print("PASS: fold merge check environment is filtered and retains PYTHONPATH/[agent] env")
