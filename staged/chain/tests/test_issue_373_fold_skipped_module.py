"""A module-level pytest skip is not a red fold, while real failures remain red."""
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
tmp = pathlib.Path(tempfile.mkdtemp(prefix="fold-skip-373--prc"))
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
(seed / "tests").mkdir()
(seed / "tests" / "test_changed.py").write_text("def test_baseline():\n    assert True\n")
git("add", "-A")
git("commit", "-q", "-m", "base")
git("push", "-q", "origin", "main")

heads = {}
for name, content in (
    ("skip", "import pytest\npytest.importorskip('module_that_does_not_exist_373')\ndef test_skipped():\n    assert True\n"),
    ("fail", "def test_failure():\n    assert False\n"),
):
    git("checkout", "-q", "-b", name, "main")
    (seed / "tests" / "test_changed.py").write_text(content)
    git("add", "-A")
    git("commit", "-q", "-m", name)
    git("push", "-q", "origin", name)
    heads[name] = git("rev-parse", "HEAD")
    git("checkout", "-q", "main")

subprocess.run(["git", "clone", "-q", str(up), str(train)], check=True, capture_output=True, env=env)
(tmp / "bin").mkdir()
gh = tmp / "bin" / "gh"
gh.write_text("#!/bin/sh\ncat \"$GH_STUB\"\n")
gh.chmod(0o755)
settings = tomllib.loads(f'''[repo]\nslug = "o/r"\ndefault_branch = "main"\ncheckout = "{train}"\nimport_guard = ""\n[agent]\nenv_deny_prefixes = ["MYAPP_"]\n''')


def fold(name):
    stub = tmp / f"{name}.json"
    stub.write_text(json.dumps({"headRefName": name, "headRefOid": heads[name], "state": "OPEN", "baseRefName": "main", "closingIssuesReferences": []}))
    subprocess.run(["git", "reset", "--hard", "-q", "origin/main"], cwd=train, env=env, capture_output=True, check=True)
    subprocess.run(["git", "clean", "-fdq"], cwd=train, env=env, capture_output=True, check=True)
    subprocess.run(["git", "checkout", "-q", "--detach", "origin/main"], cwd=train, env=env, capture_output=True, check=True)
    fold_env = {
        **env,
        "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}",
        "GH_STUB": str(stub),
        "PR_CHAIN_CONFIG": fixture_config.make(settings),
        "KIT_TRAIN": str(train),
        "KIT_REPO": "o/r",
        "KIT_PYTHON": sys.executable,
    }
    return subprocess.run([sys.executable, "-B", str(kit / "agent-kit/land/fold.py"), "373"],
                          env=fold_env, capture_output=True, text=True, check=False)


skipped = fold("skip")
assert skipped.returncode == 0, skipped.stdout[-800:] + skipped.stderr[-800:]
failed = fold("fail")
assert failed.returncode == 3, failed.stdout[-800:] + failed.stderr[-800:]
print("test_issue_373_fold_skipped_module: PASS (skip passes; assertion failure stays red)")
