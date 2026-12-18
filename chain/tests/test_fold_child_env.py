"""fold.py keeps the chain environment out of repository changelog and default ruff checks."""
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
tmp = pathlib.Path(tempfile.mkdtemp(prefix="fold-child-env--prc"))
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
(seed / "scripts").mkdir()
(seed / "changes").mkdir()
(seed / "changes" / "README.md").write_text("changelog fragments\n")
shutil.copyfile(kit / "starter-pack/scripts/changelog.py", seed / "scripts/changelog.py")
changelog = "## [Unreleased]\n\n## [1.0.0] - 2026-01-01\n"
(seed / "CHANGELOG.md").write_text(changelog)
(seed / "other-CHANGELOG.md").write_text(changelog)
git("add", "-A")
git("commit", "-q", "-m", "base")
git("push", "-q", "origin", "main")
git("checkout", "-q", "-b", "feature", "main")
(seed / "CHANGELOG.md").write_text(changelog.replace("## [Unreleased]\n", "## [Unreleased]\n\n### Fixed\n- Fixed an example (#1)\n"))
(seed / "other-CHANGELOG.md").write_text((seed / "CHANGELOG.md").read_text())
(seed / "src").mkdir()
(seed / "src" / "changed.py").write_text("value = 1\n")
git("add", "-A")
git("commit", "-q", "-m", "feature")
git("push", "-q", "origin", "feature")
head = git("rev-parse", "HEAD")
subprocess.run(["git", "clone", "-q", str(up), str(train)], check=True, capture_output=True, env=env)

log = tmp / "python-calls.jsonl"
real_python = sys.executable
wrapper = tmp / "python-wrapper"
wrapper.write_text(
    "#!/usr/bin/env python3\n"
    "import json, os, sys\n"
    f"with open({str(log)!r}, 'a') as f: f.write(json.dumps({{'args': sys.argv[1:], 'env': dict(os.environ)}}) + '\\n')\n"
    "if sys.argv[1:3] == ['-m', 'ruff']: sys.exit(0)\n"
    f"os.execv({real_python!r}, [{real_python!r}, *sys.argv[1:]])\n"
)
wrapper.chmod(0o755)
(tmp / "bin").mkdir()
gh = tmp / "bin" / "gh"
gh.write_text("#!/bin/sh\ncat \"$GH_STUB\"\n")
gh.chmod(0o755)
stub = tmp / "pr.json"
stub.write_text(json.dumps(dict(headRefName="feature", headRefOid=head, state="OPEN", baseRefName="main", closingIssuesReferences=[])))
settings = tomllib.loads(
    f'''[repo]\nslug = "o/r"\ndefault_branch = "main"\ncheckout = "{train}"\nimport_guard = ""\npython = "{wrapper}"\n[changelog]\nforbidden = ["CHANGELOG.md", "other-CHANGELOG.md"]\nfragment_dir = "changes"\n[agent]\nenv_deny_prefixes = ["MYAPP_"]\n'''
)
fold_env = {
    **env,
    "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}",
    "GH_STUB": str(stub),
    "PR_CHAIN_CONFIG": fixture_config.make(settings),
    "KIT_TRAIN": str(train),
    "KIT_REPO": "o/r",
    "KIT_PYTHON": str(wrapper),
    "GITHUB_TOKEN": "secret-token",
    "GH_TOKEN": "secret-gh-token",
    "KIT_SECRET": "chain-kit-value",
    "PR_CHAIN_SECRET": "chain-config-value",
    "MYAPP_SECRET": "chain-agent-value",
}
result = subprocess.run(
    [sys.executable, "-B", str(kit / "agent-kit/land/fold.py"), "1"],
    env=fold_env,
    capture_output=True,
    text=True,
)
assert result.returncode == 0, result.stdout[-600:] + result.stderr[-600:]
calls = [json.loads(line) for line in log.read_text().splitlines()]
changelog_calls = [c for c in calls if c["args"][:2] == ["scripts/changelog.py", "check"]]
ruff_calls = [c for c in calls if c["args"][:2] == ["-m", "ruff"]]
assert changelog_calls, f"changelog check was not run: {calls}"
assert ruff_calls, f"default ruff was not run: {calls}"
for call in changelog_calls + ruff_calls:
    leaked = [key for key in call["env"] if key.startswith(("KIT_", "PR_CHAIN_", "GH_", "GITHUB_", "MYAPP_"))]
    assert not leaked, f"chain variables reached {call['args']}: {leaked}"
print("test_fold_child_env: PASS (changelog check and default ruff receive child_env)")
