"""fold.py with [[merge_checks]]: configured commands replace the Python default, run once on matching changed files,
and a failing one stops the fold (exit 3). Scratch repo, stub gh, no network."""
import atexit
import importlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import types

import fixture_config

kit = pathlib.Path(__file__).resolve().parents[2]
tmp = pathlib.Path(tempfile.mkdtemp(prefix="mergechecks--prc"))
atexit.register(shutil.rmtree, tmp, True)
fails = []
def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": {detail}"))
    if not ok: fails.append(name)

env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "HOME": str(tmp)}
up, seed, train = tmp / "up.git", tmp / "seed", tmp / "train"
def g(*a, cwd=seed):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()
subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(up)], check=True)
subprocess.run(["git", "clone", "-q", str(up), str(seed)], check=True, capture_output=True, env=env)
g("checkout", "-q", "-b", "main"); (seed / "README.md").write_text("x\n"); g("add", "-A"); g("commit", "-q", "-m", "base"); g("push", "-q", "origin", "main")
(seed / "src").mkdir()
(seed / "src" / "legacy.rs").write_text("fn legacy() {}\n")
g("add", "src/legacy.rs")
g("commit", "-q", "-m", "add legacy source")
g("push", "-q", "origin", "main")

def branch(name, text):
    g("checkout", "-q", "-b", name, "main"); (seed / "src").mkdir(exist_ok=True)
    (seed / "src" / "lib.rs").write_text(text); (seed / "src" / "notes.txt").write_text("n\n")
    g("add", "-A"); g("commit", "-q", "-m", name); g("push", "-q", "origin", name); sha = g("rev-parse", "HEAD"); g("checkout", "-q", "main")
    return sha
heads = {"good": branch("good", "fn ok() {}\n"), "bad": branch("bad", "fn BAD() {}\n")}

g("checkout", "-q", "-b", "deleted", "main")
(seed / "src" / "legacy.rs").unlink()
g("add", "-A")
g("commit", "-q", "-m", "delete legacy source")
g("push", "-q", "origin", "deleted")
heads["deleted"] = g("rev-parse", "HEAD")
g("checkout", "-q", "main")
subprocess.run(["git", "clone", "-q", str(up), str(train)], check=True, capture_output=True, env=env)

(tmp / "bin").mkdir()
gh = tmp / "bin" / "gh"
gh.write_text("#!/bin/sh\ncat \"$GH_STUB\"\n"); gh.chmod(0o755)
log = tmp / "ran.txt"
deleted_suite_log = tmp / "deleted-suite-ran.txt"
deleted_file_log = tmp / "deleted-file-check.log"
settings = json.loads(pathlib.Path(fixture_config.__file__).with_name("test-settings.json").read_text(encoding="utf-8"))
settings["repo"].update(slug="o/r", default_branch="main", checkout=str(train), import_guard="")
settings["changelog"] = {"forbidden": ["CHANGELOG.md"], "fragment_dir": ""}
rs_lint = {"name": "rs-lint", "match": ["*.rs"],
           "cmd": ["sh", "-c", f'echo "$@" >> {log}; ! grep -l BAD "$@"', "x", "{files}"]}
md_never = {"name": "md-never", "match": ["docs/*.md"], "cmd": ["false"]}
deleted_suite = {"name": "deleted-suite", "match": ["src/legacy.rs"],
                 "cmd": ["sh", "-c", f'echo ran >> {deleted_suite_log}']}
deleted_file = {"name": "deleted-file", "match": ["src/legacy.rs"],
                "cmd": ["sh", "-c", f'echo "$@" >> {deleted_file_log}; for file do test -e "$file" || exit 23; done',
                        "x", "{files}"]}
settings["merge_checks"] = [rs_lint, md_never, deleted_suite, deleted_file]
config_json = fixture_config.make(settings)

def fold(name, config):
    stub = tmp / f"{name}.json"
    stub.write_text(json.dumps(dict(headRefName=name, headRefOid=heads[name], state="OPEN", baseRefName="main", closingIssuesReferences=[])))
    subprocess.run(["git", "checkout", "-q", "--detach", "origin/main"], cwd=train, env=env, capture_output=True)
    e = {**env, "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}", "GH_STUB": str(stub), "PR_CHAIN_CONFIG": config,
         "KIT_TRAIN": str(train), "KIT_REPO": "o/r", "KIT_PYTHON": sys.executable}
    return subprocess.run([sys.executable, "-B", str(kit / "agent-kit/land/fold.py"), "1"], env=e, capture_output=True, text=True)

r = fold("good", config_json)
check("a passing configured check: fold exits 0", r.returncode == 0, r.stdout[-400:] + r.stderr[-400:])
check("the summary names the configured checks", "checks rs-lint, md-never" in r.stdout, r.stdout[-300:])
check("the check got only the matching changed file", log.exists() and log.read_text().split() == ["src/lib.rs"], log.read_text() if log.exists() else "not run")
check("a check with no matching file does not run", "md-never:" not in r.stdout, r.stdout[-300:])
check("no Python default when checks are configured", "ruff" not in r.stdout and "pytest" not in r.stdout, r.stdout[-300:])
r = fold("bad", config_json)
check("a failing configured check stops the fold with exit 3", r.returncode == 3, f"rc={r.returncode} " + r.stdout[-300:] + r.stderr[-300:])
check("the failure names the check", "rs-lint: " in r.stdout, r.stdout[-300:])
r = fold("deleted", config_json)
check("a deleted matching file runs a suite-wide configured check",
      deleted_suite_log.exists() and deleted_suite_log.read_text() == "ran\n", r.stdout[-300:] + r.stderr[-300:])
check("a deleted matching path is omitted from file-scoped checks",
      r.returncode == 0 and not deleted_file_log.exists(), r.stdout[-300:] + r.stderr[-300:])

# A warning from an early file must not obscure a later silent failure in the finding.
sys.path.insert(0, str(kit / "chain"))
chain_steps = importlib.import_module("chain_steps")

early = tmp / "early.sh"
late = tmp / "later.sh"
early.write_text("echo early-out; echo early-warning >&2; echo after-warning\n")
late.write_text("exit 23\n")
loop = (f'for t in "{early}" "{late}"; do sh "$t" || '
        '{ rc=$?; echo "FAILED $t exit $rc"; exit $rc; }; done')
settings["merge_checks"] = [rs_lint, md_never, {"name": "script-check", "match": ["*.rs"], "cmd": ["sh", "-c", loop]}]
r = fold("good", fixture_config.make(settings))
work = tmp / "work"
(work / "prs" / "1").mkdir(parents=True)
class FoldRed(Exception):
    pass
pc = types.SimpleNamespace(FoldRed=FoldRed, FoldResource=type("FoldResource", (FoldRed,), {}),
                           fold_or_red=lambda pr: FoldRed(r.stdout[-3000:]),
                           base_remote_ref=lambda: "origin/main", CFG=types.SimpleNamespace(branch="main"),
                           branch_head=lambda info: heads["good"], pr_info=lambda pr: {}, WORK=work,
                           log=lambda *args: None, DRY=False, set_state=lambda *args, **kwargs: None)
ctx = types.SimpleNamespace(pc=pc, pr=1, counts={"rounds": 1})
check("silent configured check failure stops the fold", r.returncode == 3, f"rc={r.returncode}")
chain_steps.fold_main(ctx, {})
finding = ctx.vp.read_text()
check("finding preserves output order and names silent failure and exit code",
      f"early-out\n    early-warning\n    after-warning\n    FAILED {late} exit 23" in finding
      and "script-check: exit 23" in finding, finding[-1000:])

print("\nall passed" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)
