"""A failing suite test is rerun once before a fold is rejected."""

import atexit
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

kit = pathlib.Path(__file__).resolve().parents[2]
tmp = pathlib.Path(tempfile.mkdtemp(prefix="mergechecks--prc"))
atexit.register(shutil.rmtree, tmp, True)
fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": {detail}"))
    if not ok:
        fails.append(name)


env = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
    "HOME": str(tmp),
}
up, seed, train = tmp / "up.git", tmp / "seed", tmp / "train"
fold_script = pathlib.Path(
    os.environ.get("PRC_FOLD_SCRIPT", kit / "agent-kit/land/fold.py")
)


def g(*a, cwd=seed):
    return subprocess.run(
        ["git", *a], cwd=cwd, check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(up)], check=True)
subprocess.run(
    ["git", "clone", "-q", str(up), str(seed)], check=True, capture_output=True, env=env
)
g("checkout", "-q", "-b", "main")
(seed / "README.md").write_text("x\n")
g("add", "-A")
g("commit", "-q", "-m", "base")
g("push", "-q", "origin", "main")


def branch(name, text):
    g("checkout", "-q", "-b", name, "main")
    (seed / "src").mkdir(exist_ok=True)
    (seed / "src" / "lib.rs").write_text(text)
    (seed / "src" / "notes.txt").write_text("n\n")
    g("add", "-A")
    g("commit", "-q", "-m", name)
    g("push", "-q", "origin", name)
    sha = g("rev-parse", "HEAD")
    g("checkout", "-q", "main")
    return sha


(seed / "tests").mkdir()
(seed / "tests/test_flaky.py").write_text(
    "import os, pathlib, sys\nstate = pathlib.Path(os.environ['FLAKE_STATE'])\nfirst = not state.exists()\nstate.touch()\nprint('first failure' if first else 'second output')\nsys.exit(1 if first or os.environ.get('ALWAYS_FAIL') else 0)\n"
)
g("add", "tests/test_flaky.py")
g("commit", "-q", "-m", "test fixture")
g("push", "-q", "origin", "main")
heads = {"good": branch("good", "fn ok() {}\n"), "bad": branch("bad", "fn BAD() {}\n")}
subprocess.run(
    ["git", "clone", "-q", str(up), str(train)],
    check=True,
    capture_output=True,
    env=env,
)

(tmp / "bin").mkdir()
gh = tmp / "bin" / "gh"
gh.write_text('#!/bin/sh\ncat "$GH_STUB"\n')
gh.chmod(0o755)
log = tmp / "ran.txt"
(tmp / "pr-chain.toml").write_text(f"""
[repo]
slug = "o/r"
default_branch = "main"
checkout = "{train}"
import_guard = ""
[changelog]
forbidden = ["CHANGELOG.md"]
fragment_dir = ""
[[merge_checks]]
name = "rs-lint"
match = ["*.rs"]
cmd = ["sh", "-c", "echo \\"$@\\" >> {log}; ! grep -l BAD \\"$@\\"", "x", "{{files}}"]
[[merge_checks]]
name = "md-never"
match = ["docs/*.md"]
cmd = ["false"]
""")


def fold(name):
    stub = tmp / f"{name}.json"
    stub.write_text(
        json.dumps(
            {
                "headRefName": name,
                "headRefOid": heads[name],
                "state": "OPEN",
                "baseRefName": "main",
                "closingIssuesReferences": [],
            }
        )
    )
    subprocess.run(
        ["git", "checkout", "-q", "--detach", "origin/main"],
        cwd=train,
        env=env,
        capture_output=True,
        check=True,
    )
    e = {
        **env,
        "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}",
        "GH_STUB": str(stub),
        "PR_CHAIN_CONFIG": str(tmp / "pr-chain.toml"),
        "FLAKE_STATE": str(tmp / "state"),
        "ALWAYS_FAIL": os.environ.get("ALWAYS_FAIL", ""),
        "KIT_TRAIN": str(train),
        "KIT_REPO": "o/r",
        "KIT_PYTHON": sys.executable,
    }
    return subprocess.run(
        [sys.executable, "-B", str(fold_script), "1"],
        env=e,
        check=False,
        capture_output=True,
        text=True,
    )


config = tmp / "pr-chain.toml"
text = config.read_text()
text = text[: text.index("[[merge_checks]]")]
text += '\n[[merge_checks]]\nname = "python-suite"\nmatch = ["*.rs"]\n'
text += (
    "cmd = "
    + json.dumps(
        [
            "sh",
            "-c",
            "python -B ./tests/test_flaky.py || { rc=$?; echo FAILED ./tests/test_flaky.py exit $rc; exit $rc; }",
        ]
    )
    + "\ntimeout = 30\n"
)
config.write_text(text)
r = fold("good")
check(
    "transient test passes the fold",
    r.returncode == 0,
    r.stdout[-1000:] + r.stderr[-500:],
)
check(
    "transient test records fold-flake and file",
    "fold-flake" in r.stdout and "tests/test_flaky.py" in r.stdout,
    r.stdout[-1000:],
)
check(
    "transient test preserves dot-prefixed first marker",
    '"first": "FAILED ./tests/test_flaky.py exit 1"' in r.stdout,
    r.stdout[-1000:],
)
(tmp / "state").unlink(missing_ok=True)
os.environ["ALWAYS_FAIL"] = "1"
r = fold("good")
check(
    "persistent test remains red with both outputs",
    r.returncode == 3 and "first failure" in r.stdout and "second output" in r.stdout,
    r.stdout[-1000:],
)
print("all passed" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
