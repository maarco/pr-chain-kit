"""Fold only changed standalone tests and keep timeout findings distinct."""
import atexit
import importlib
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import types

import fixture_config

root = pathlib.Path(__file__).resolve().parents[2]
tmp = pathlib.Path(tempfile.mkdtemp(prefix="issue494-fold-"))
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
up, seed, train = (tmp / name for name in ("up.git", "seed", "train"))


def run(*args, cwd=None, env_override=None):
    return subprocess.run(args, cwd=cwd, env=env_override or env, check=True,
                          capture_output=True, text=True).stdout.strip()


def git(*args):
    return run("git", *args, cwd=seed)


subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(up)], check=True)
subprocess.run(["git", "clone", "-q", str(up), str(seed)], check=True, capture_output=True, env=env)
git("checkout", "-q", "-b", "main")
(seed / "README.md").write_text("base\n")
(seed / "tests").mkdir()
(seed / "tests" / "test_timeout.py").write_text(
    "import os, pathlib, sys\n"
    "state = pathlib.Path(os.environ['FLAKE_STATE'])\n"
    "if not state.exists():\n"
    "    state.touch()\n"
    "    print('first attempt timed out')\n"
    "    sys.exit(124)\n"
    "print('isolated retry passed')\n"
)
git("add", "-A")
git("commit", "-q", "-m", "base")
git("push", "-q", "origin", "main")


def branch(name, changed_file, contents, also=()):
    git("checkout", "-q", "-b", name, "main")
    for rel, text in ((changed_file, contents), *also):
        path = seed / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git("add", "-A")
    git("commit", "-q", "-m", name)
    git("push", "-q", "origin", name)
    head = git("rev-parse", "HEAD")
    git("checkout", "-q", "main")
    return head


timeout_test = "tests/test_timeout.py"
test_contents = (seed / timeout_test).read_text()
heads = {
    "source-only": branch("source-only", "src/lib.py", "value = 1\n"),
    "test-timeout": branch("test-timeout", timeout_test, "# changed\n" + test_contents),
}
subprocess.run(["git", "clone", "-q", str(up), str(train)], check=True, capture_output=True, env=env)

(tmp / "bin").mkdir()
gh = tmp / "bin" / "gh"
gh.write_text('#!/bin/sh\ncat "$GH_STUB"\n')
gh.chmod(0o755)

settings = json.loads(pathlib.Path(fixture_config.__file__).with_name("test-settings.json").read_text(encoding="utf-8"))
settings["repo"].update(slug="o/r", default_branch="main", checkout=str(train), import_guard="")
settings["changelog"] = {"forbidden": ["CHANGELOG.md"], "fragment_dir": ""}
settings["merge_checks"] = [{
    "name": "python-suite",
    "match": ["*.py"],
    "cmd": ["python", "-B", "{files}"],
    "timeout": 10,
}]
config = fixture_config.make(settings)
fold_script = root / "agent-kit" / "land" / "fold.py"


def fold(name, **extra_env):
    stub = tmp / f"{name}.json"
    stub.write_text(json.dumps({
        "headRefName": name,
        "headRefOid": heads[name],
        "state": "OPEN",
        "baseRefName": "main",
        "closingIssuesReferences": [],
    }))
    subprocess.run(["git", "checkout", "-q", "--detach", "origin/main"], cwd=train, env=env,
                   capture_output=True, check=True)
    child_env = {
        **env,
        **extra_env,
        "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}",
        "GH_STUB": str(stub),
        "PR_CHAIN_CONFIG": config,
        "KIT_TRAIN": str(train),
        "KIT_REPO": "o/r",
        "KIT_PYTHON": sys.executable,
    }
    return subprocess.run([sys.executable, "-B", str(fold_script), "494"], env=child_env,
                          check=False, capture_output=True, text=True)


suite_marker = tmp / "full-suite-ran"
settings["merge_checks"][0]["cmd"] = ["sh", "-c", f"echo ran > {suite_marker}"]
config = fixture_config.make(settings)
r = fold("source-only")
check(
    "source-only change defers the full Python suite to CI",
    r.returncode == 0 and not suite_marker.exists() and "deferred to CI" in r.stdout,
    f"rc={r.returncode}\n{r.stdout[-1200:]}{r.stderr[-400:]}",
)

settings["merge_checks"][0]["cmd"] = ["python", "-B", "{files}"]
config = fixture_config.make(settings)
state = tmp / "flake-state"
r = fold("test-timeout", FLAKE_STATE=str(state))
check(
    "exit 124 test is retried alone and a passing retry keeps the fold clean",
    r.returncode == 0 and "fold-flake" in r.stdout and "isolated retry passed" in r.stdout,
    f"rc={r.returncode}\n{r.stdout[-1200:]}{r.stderr[-400:]}",
)


def fold_events(stdout):
    events = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("stage") == "fold-test-result":
            events.append(event)
    return events


# A configured cmd without {files} is a whole-suite command: the fold still runs only the changed test file.
settings["merge_checks"][0]["cmd"] = ["sh", "-c", "echo WHOLE-SUITE-RAN; exit 0"]
config = fixture_config.make(settings)
r = fold("test-timeout", FLAKE_STATE=str(tmp / "unused-state"))
check(
    "a whole-suite cmd without {files} is not run; the changed test file runs on its own",
    "WHOLE-SUITE-RAN" not in r.stdout and "test_timeout.py" in r.stdout,
    f"rc={r.returncode}\n{r.stdout[-1200:]}{r.stderr[-400:]}",
)

# A first-run timeout followed by a real retry failure is labelled by the retry: failed, not timeout.
settings["merge_checks"][0]["cmd"] = ["python", "-B", "{files}"]
config = fixture_config.make(settings)
heads["test-real-fail"] = branch(
    "test-real-fail", "tests/test_realfail.py",
    "import os, pathlib, sys\n"
    "state = pathlib.Path(os.environ['FLAKE_STATE'])\n"
    "if not state.exists():\n"
    "    state.touch()\n"
    "    print('first attempt timed out')\n"
    "    sys.exit(124)\n"
    "print('retry failed for real')\n"
    "sys.exit(7)\n",
)
r = fold("test-real-fail", FLAKE_STATE=str(tmp / "realfail-state"))
check(
    "timed-out first run then a real retry failure is labelled failed, not timeout",
    [(e["test"], e["result"]) for e in fold_events(r.stdout)] == [("tests/test_realfail.py", "failed")],
    f"rc={r.returncode}\n{r.stdout[-1200:]}{r.stderr[-400:]}",
)

# A flaky test does not stop the changed tests after it: a real failure after it is still run and reported.
FLAKY_A = (
    "import os, pathlib, sys\n"
    "state = pathlib.Path(os.environ['FLAKE_STATE'])\n"
    "if not state.exists():\n"
    "    state.touch()\n"
    "    print('a first attempt timed out')\n"
    "    sys.exit(124)\n"
    "print('a retry passed')\n"
)
BROKEN_B = "print('B-RAN')\nimport sys\nsys.exit(7)\n"
heads["flake-then-fail"] = branch("flake-then-fail", "tests/test_a_flaky.py", FLAKY_A,
                                  also=(("tests/test_b_broken.py", BROKEN_B),))
r = fold("flake-then-fail", FLAKE_STATE=str(tmp / "flake-then-fail-state"))
check(
    "a flaky test does not stop the changed tests after it: the failure after it is run and reported",
    r.returncode == 3 and "B-RAN" in r.stdout and "fold-flake" in r.stdout
    and "cmd has no {files}" not in r.stdout
    and [(e["test"], e["result"]) for e in fold_events(r.stdout)] == [("tests/test_b_broken.py", "failed")],
    f"rc={r.returncode}\n{r.stdout[-1200:]}{r.stderr[-400:]}",
)

# A cmd without {files} prints one line per check saying each changed test file runs as a standalone script.
settings["merge_checks"][0]["cmd"] = ["sh", "-c", "echo WHOLE-SUITE-RAN; exit 0"]
config = fixture_config.make(settings)
r = fold("flake-then-fail", FLAKE_STATE=str(tmp / "flake-no-files-state"))
check(
    "a cmd without {files} prints the standalone-run line once per check",
    r.stdout.count("python-suite: cmd has no {files}; running each changed test file as a standalone script") == 1
    and "WHOLE-SUITE-RAN" not in r.stdout and "B-RAN" in r.stdout,
    f"rc={r.returncode}\n{r.stdout[-1200:]}{r.stderr[-400:]}",
)

# A timed-out test gets one isolated retry even when its first run used the suite time budget.
HANG_ONCE = (
    "import os, pathlib, time\n"
    "with open(os.environ['TIMEOUT_LOG'], 'a') as log:\n"
    "    print('run', file=log)\n"
    "state = pathlib.Path(os.environ['TIMEOUT_STATE'])\n"
    "if not state.exists():\n"
    "    state.touch()\n"
    "    time.sleep(60)\n"
    "print('isolated retry passed')\n"
)
settings["merge_checks"][0]["timeout"] = 2
config = fixture_config.make(settings)
heads["hang-once"] = branch(
    "hang-once", "tests/test_hang_once.py", HANG_ONCE,
    also=(("tests/test_z_after_timeout.py", "print('AFTER-RAN')\n"),),
)
timeout_log = tmp / "timeout-log"
timeout_state = tmp / "timeout-state"
r = fold("hang-once", TIMEOUT_LOG=str(timeout_log), TIMEOUT_STATE=str(timeout_state))
timeout_runs = timeout_log.read_text().splitlines() if timeout_log.exists() else []
check(
    "process-timeout retry passes and keeps the fold clean",
    r.returncode == 0 and timeout_runs == ["run", "run"]
    and "fold-flake" in r.stdout and "isolated retry passed" in r.stdout
    and "remaining changed tests deferred to CI after isolated retry" in r.stdout
    and "AFTER-RAN" not in r.stdout,
    f"runs={timeout_runs} rc={r.returncode}\n{r.stdout[-1200:]}{r.stderr[-400:]}",
)

# A persistent process timeout gets one isolated retry and remains a timeout finding.
HANG = (
    "import os, time\n"
    "with open(os.environ['HANG_LOG'], 'a') as log:\n"
    "    print('run', file=log)\n"
    "time.sleep(60)\n"
)
settings["merge_checks"][0]["cmd"] = ["python", "-B", "{files}"]
settings["merge_checks"][0]["timeout"] = 2
config = fixture_config.make(settings)
heads["hang"] = branch("hang", "tests/test_hang.py", HANG)
hang_log = tmp / "hang-log"
r = fold("hang", HANG_LOG=str(hang_log))
hang_stdout = r.stdout
hang_events = fold_events(hang_stdout)
hang_runs = hang_log.read_text().splitlines() if hang_log.exists() else []
check(
    "a timed-out test is retried alone and a repeated timeout remains a timeout finding",
    r.returncode == 3 and hang_runs == ["run", "run"]
    and [(e["test"], e["result"]) for e in hang_events] == [("tests/test_hang.py", "timeout")]
    and hang_events[0]["retry"].startswith("timed out after")
    and "Rerun ./tests/test_hang.py: timed out after" in hang_stdout,
    f"runs={hang_runs} rc={r.returncode}\n{r.stdout[-1200:]}{r.stderr[-400:]}",
)
settings["merge_checks"][0]["timeout"] = 10
config = fixture_config.make(settings)

# An exhausted shared time budget reports the first unrun test as a timeout, not as a deferral.
settings["merge_checks"][0]["timeout"] = 0
config = fixture_config.make(settings)
budget = fold("test-timeout", FLAKE_STATE=str(tmp / "unused-state"))
check(
    "exhausted fold time budget reports the first unrun test as a timeout",
    budget.returncode == 3
    and [(e["test"], e["result"]) for e in fold_events(budget.stdout)] == [("tests/test_timeout.py", "timeout")]
    and "deferred to CI" not in budget.stdout and "blocked by its time budget" in budget.stdout,
    f"rc={budget.returncode}\n{budget.stdout[-1200:]}{budget.stderr[-400:]}",
)
settings["merge_checks"][0]["timeout"] = 10
config = fixture_config.make(settings)
long_failures = [(f"tests/test_{letter}_long_fail.py",
                  f"print({letter!r} * 900)\nraise SystemExit(7)\n") for letter in "abcd"]
heads["many-failures"] = branch("many-failures", *long_failures[0], also=tuple(long_failures[1:]))
multiple = fold("many-failures")

os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(tmp / "work")
(tmp / "work" / "prs" / "494").mkdir(parents=True)
sys.path.insert(0, str(root / "chain"))
loader = importlib.machinery.SourceFileLoader("prchain_issue494", str(root / "bin" / "pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
chain_steps = importlib.import_module("chain_steps")


class FoldRed(RuntimeError):
    pass


class FoldResource(FoldRed):
    pass


pc.WORK = tmp / "work"
pc.CFG = types.SimpleNamespace(branch="main")
pc.FoldRed = FoldRed
pc.FoldResource = FoldResource
pc.DRY = True
pc.log = lambda *_args: None
pc.release = lambda *_args: None
pc.branch_head = lambda _info: "head"
pc.pr_info = lambda _pr: {}
pc.base_remote_ref = lambda: "origin/main"
fold_error_tail = getattr(pc, "fold_error_tail", lambda output: output[-3000:])
pc.fold_or_red = lambda _pr: FoldRed(fold_error_tail(multiple.stdout + multiple.stderr))
multi_ctx = types.SimpleNamespace(pc=pc, pr=494, counts={"rounds": 1})
chain_steps.fold_main(multi_ctx, {})
multi_finding = multi_ctx.vp.read_text()
check(
    "all failed changed tests survive the fold error tail and reach the finding parser",
    multiple.returncode == 3
    and all(f"fold-test:{path}" in multi_finding for path, _ in long_failures),
    multi_finding[-1800:],
)
events = [
    ("chain/tests/test_shared_cli_build.py", "timeout"),
    ("chain/tests/test_batch_land.py", "timeout"),
    ("chain/tests/test_shared_cli_build.py", "failed"),
]
keys, findings = [], []
for test, result in events:
    event = json.dumps({"stage": "fold-test-result", "test": test, "result": result,
                        "first": "FAILED test exit 124", "retry": "timed out"})
    pc.fold_or_red = lambda _pr, event=event: FoldRed(event)
    ctx = types.SimpleNamespace(pc=pc, pr=494, counts={"rounds": 1})
    chain_steps.fold_main(ctx, {})
    finding = ctx.vp.read_text()
    keys.append(pc.finding_key(finding))
    findings.append(finding)
check(
    "different timed-out tests and a normal failure have distinct finding keys",
    len(set(keys)) == 3,
    repr(keys),
)
check(
    "timeout finding names the failing test and timeout type",
    "test_shared_cli_build.py" in findings[0] and "timeout" in findings[0].lower(),
    findings[0],
)

ctx = types.SimpleNamespace(pc=pc, pr=494, counts={"rounds": 1})
pc.fold_or_red = lambda _pr: FoldRed(budget.stdout)
chain_steps.fold_main(ctx, {})
budget_finding = ctx.vp.read_text()
check(
    "exhausted fold time budget reaches the fixer as a fold timeout, not a generic fold failure",
    "P1 fold-timeout:tests/test_timeout.py" in budget_finding and "P1 fold:0" not in budget_finding,
    budget_finding,
)
check(
    "a fold timeout for a test that never ran says so and does not tell the fixer to fix that test",
    "did not run: the fold time budget ran out first" in budget_finding
    and "the fold must fit its time budget" in budget_finding
    and "rerun and fix" not in budget_finding and "BLOCKED" in budget_finding,
    budget_finding,
)
ctx = types.SimpleNamespace(pc=pc, pr=494, counts={"rounds": 1})
pc.fold_or_red = lambda _pr: FoldRed(hang_stdout)
chain_steps.fold_main(ctx, {})
hang_finding = ctx.vp.read_text()
check(
    "a repeated process-timeout names the timed-out test after its isolated retry",
    "P1 fold-timeout:tests/test_hang.py" in hang_finding
    and "tests/test_hang.py did not finish in the fold" in hang_finding
    and "rerun and fix it" in hang_finding,
    hang_finding,
)

ctx = types.SimpleNamespace(pc=pc, pr=494, counts={"rounds": 1})
cut = json.dumps({"stage": "fold-test-result", "test": "tests/test_slow.py", "result": "timeout",
                  "first": "FAILED ./tests/test_slow.py exit 1",
                  "retry": f"timed out after 12 s; {chain_steps.FOLD_BUDGET_CUT}"})
pc.fold_or_red = lambda _pr: FoldRed(cut)
chain_steps.fold_main(ctx, {})
cut_finding = ctx.vp.read_text()
check(
    "a rerun the fold time budget cut short blames the budget, not the test",
    "the rerun of tests/test_slow.py was cut short when the fold time budget ran out" in cut_finding
    and "rerun and fix" not in cut_finding and "BLOCKED" in cut_finding,
    cut_finding,
)

print("\nall passed" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)
