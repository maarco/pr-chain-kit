"""The default fold check accepts pytest's no-tests exit but rejects failures."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

kit = Path(__file__).resolve().parents[2]

with tempfile.TemporaryDirectory(prefix="fold-pytest-") as raw:
    tmp = Path(raw)
    env = {**os.environ, "HOME": os.environ["HOME"], "PYTHONDONTWRITEBYTECODE": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    upstream, seed, train = tmp / "up.git", tmp / "seed", tmp / "train"

    def git(*args):
        return subprocess.run(["git", *args], cwd=seed, env=env, check=True,
                              capture_output=True, text=True).stdout.strip()

    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(upstream)], check=True, env=env)
    subprocess.run(["git", "clone", "-q", str(upstream), str(seed)], check=True, env=env, capture_output=True)
    git("checkout", "-q", "-b", "main")
    (seed / "README.md").write_text("base\n")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("push", "-q", "origin", "main")
    heads = {}
    for name, content in {
        "skipped": "import pytest\npytest.importorskip('missing_optional_dependency_373')\n",
        "empty": "# no tests\n",
        "failed": "def test_failure():\n    assert False\n",
        "error": "raise RuntimeError('collection error')\n",
    }.items():
        git("checkout", "-q", "-b", name, "main")
        (seed / "test_example.py").write_text(content)
        git("add", "-A")
        git("commit", "-q", "-m", name)
        git("push", "-q", "origin", name)
        heads[name] = git("rev-parse", "HEAD")
    subprocess.run(["git", "clone", "-q", str(upstream), str(train)], check=True, env=env, capture_output=True)
    (tmp / "bin").mkdir()
    gh = tmp / "bin" / "gh"
    gh.write_text('#!/bin/sh\ncat "$GH_STUB"\n')
    gh.chmod(0o755)
    config = tmp / "pr-chain.toml"
    config.write_text(f'''[repo]\nslug = "o/r"\ndefault_branch = "main"\ncheckout = "{train}"\nimport_guard = ""\npython = "{sys.executable}"\n[changelog]\nfragment_dir = ""\n''')
    for name, expected, output in [("skipped", 0, "1 skipped"), ("empty", 0, "no tests ran"),
                                   ("failed", 3, "1 failed"), ("error", 3, "1 error")]:
        stub = tmp / "pr.json"
        stub.write_text(json.dumps({"headRefName": name, "headRefOid": heads[name], "state": "OPEN",
                                        "baseRefName": "main", "closingIssuesReferences": []}))
        fold_env = {**env, "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}", "GH_STUB": str(stub),
                    "PR_CHAIN_CONFIG": str(config), "KIT_TRAIN": str(train), "KIT_REPO": "o/r",
                    "KIT_PYTHON": sys.executable}
        result = subprocess.run([sys.executable, "-B", str(kit / "agent-kit/land/fold.py"), "1"],
                                env=fold_env, capture_output=True, text=True, check=False)
        assert result.returncode == expected, f"{name}: expected {expected}, got {result.returncode}: {result.stdout} {result.stderr}"
        assert output in result.stdout, result.stdout
print("issue 373 fold pytest: PASS")
