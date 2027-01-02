#!/usr/bin/env python3
"""Merge the base branch in the train worktree, check it, and push normally.

Usage: fold.py <pr> [--push]
WRITES: a merge commit in the KIT_TRAIN worktree (detached head); with --push, also pushes it to the PR branch on GitHub.
Without --push it stops after the checks. A conflict stops with the merge left open for a hand resolve;
after resolving and committing, run it again with --push (it then skips the merge and only checks + pushes).
Changelog-only conflicts are resolved with the sibling changelog_merge.py. When the configured base has
scripts/changelog.py (the changes/ entry files), a PR's own new CHANGELOG bullets then move into changes/<issue>.<section>.md in a separate commit
and both changelog copies go back to the base branch's text; anything but pure new entries stops for a hand move.
Exit 0 = pushed (or checks passed without --push), 2 = conflict, 3 = checks failed, 1 = anything else.
Reads: KIT_REPO, KIT_TRAIN, KIT_PYTHON, PR_CHAIN_CHECK_SLOTS, PR_CHAIN_CHECK_SLOT_DIR, PR_CHAIN_FOLD_LIMIT,
PR_CHAIN_FOLD_SLOT_WAIT_LIMIT, PR_CHAIN_KNOWN_SLOW
(JSON, test file to time: the base branch alone could not finish it on this host then, so it is left to required CI).
"""
import fcntl
import fnmatch
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import time
from contextlib import contextmanager

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "chain"))
import kit  # noqa: E402
import config  # noqa: E402
import github
from config import CFG  # noqa: E402
config.ensure_standalone()
kit.configure(CFG)

R = kit.REPO
WT = kit.TRAIN
PY = kit.PYTHON
pr, push = sys.argv[1], "--push" in sys.argv
LIMIT = float(os.environ.get("PR_CHAIN_FOLD_LIMIT") or 0)  # seconds; bin/pr-chain sets it. Waiting for a check slot is free (#1304)
SLOT_WAIT_LIMIT = float(os.environ.get("PR_CHAIN_FOLD_SLOT_WAIT_LIMIT", "7200"))  # accumulated host-slot wait (#1304)
SLOT_WAITED = 0.0


def out_of_time(*_):
    sys.stdout.flush()
    print(f"fold.py: timed out after {LIMIT:g} s", file=sys.stderr, flush=True)
    os.killpg(0, signal.SIGKILL)  # bin/pr-chain gives this process a group of its own: no check stays behind


def slot_wait_expired():
    print(f"fold.py: timed out after {SLOT_WAIT_LIMIT:g} s waiting for host check slot", file=sys.stderr, flush=True)
    raise SystemExit(1)


if LIMIT:
    signal.signal(signal.SIGALRM, out_of_time)
    signal.setitimer(signal.ITIMER_REAL, LIMIT)


def run(*cmd, check=True, merge_output=False, **kw):
    p = subprocess.run(cmd, cwd=WT, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT if merge_output else subprocess.PIPE, text=True, check=False, **kw)
    if check and p.returncode:
        sys.exit(f"STOP: {' '.join(cmd[:4])}: {(p.stderr or p.stdout)[-600:]}")
    return p


def dev_run(*cmd, check=True, **kw):
    """Run a check in the merged worktree's CI-equivalent environment: [repo] run_prefix ({wt} = the worktree),
    else the configured python for `python ...` commands."""
    if CFG.run_prefix:
        return run(*[a.replace("{wt}", str(WT)) for a in CFG.run_prefix], *cmd, check=check, **kw)
    return run(str(PY) if cmd[0] == "python" else cmd[0], *cmd[1:], check=check, **kw)


def check_slot_count():
    raw = os.environ.get("PR_CHAIN_CHECK_SLOTS", "1")
    try:
        slots = int(raw)
    except ValueError:
        raise SystemExit("PR_CHAIN_CHECK_SLOTS must be a positive integer") from None
    if slots < 1:
        raise SystemExit("PR_CHAIN_CHECK_SLOTS must be a positive integer")
    return slots


def check_slot_dir():
    configured = os.environ.get("PR_CHAIN_CHECK_SLOT_DIR")
    directory = pathlib.Path(configured or "/tmp/pr-chain-check-slots")
    if configured:
        if not directory.is_absolute():
            raise SystemExit("PR_CHAIN_CHECK_SLOT_DIR must be an absolute path")
        directory.mkdir(parents=True, exist_ok=True)
        if not directory.is_dir():
            raise SystemExit(f"PR_CHAIN_CHECK_SLOT_DIR is not a directory: {directory}")
        return directory
    try:
        os.mkdir(directory, 0o1777)
    except FileExistsError:
        pass
    if directory.is_symlink() or not directory.is_dir():
        raise SystemExit("/tmp/pr-chain-check-slots must be a real directory")
    info = directory.stat()
    if (info.st_mode & 0o1777) != 0o1777:
        if info.st_uid != os.getuid():
            raise SystemExit("/tmp/pr-chain-check-slots must be sticky and world-writable")
        directory.chmod(0o1777)
    return directory


@contextmanager
def host_check_slot(name):
    global SLOT_WAITED
    slots = check_slot_count()
    directory = check_slot_dir()
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    acquired = None
    waiting = False
    slot_wait_started = None
    left = signal.setitimer(signal.ITIMER_REAL, 0)[0]  # the clock stands still until the slot is there
    while acquired is None:
        if slot_wait_started is not None and SLOT_WAIT_LIMIT - SLOT_WAITED <= time.monotonic() - slot_wait_started:
            slot_wait_expired()
        for number in range(1, slots + 1):
            path = directory / f"slot-{number}.lock"
            try:
                fd = os.open(path, flags | os.O_EXCL, 0o666)
            except FileExistsError:
                fd = os.open(path, flags, 0o666)
            else:
                os.fchmod(fd, 0o666)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                continue
            acquired = (fd, number)
            break
        if acquired is None:
            if not waiting:
                held = ", ".join(f"{number}/{slots}" for number in range(1, slots + 1))
                print(f"{name}: waiting for host check slot(s) {held}", flush=True)
                waiting = True
                slot_wait_started = time.monotonic()
            remaining = SLOT_WAIT_LIMIT - SLOT_WAITED - (time.monotonic() - slot_wait_started)
            if remaining <= 0:
                slot_wait_expired()
            time.sleep(min(0.1, remaining))
        elif slot_wait_started is not None:
            SLOT_WAITED += time.monotonic() - slot_wait_started
    fd, number = acquired
    if left:
        signal.setitimer(signal.ITIMER_REAL, left)
    if waiting or number > 1:
        print(f"{name}: acquired host check slot {number}/{slots}", flush=True)
    try:
        yield fd
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
        time.sleep(0.25)  # others ask every 0.1 s; without this pause the next test file here would nearly always win


def check_env():
    env = config.child_env()
    src = [str(p) for g in CFG.src_globs for p in sorted(WT.glob(g))]
    env["PYTHONPATH"] = os.pathsep.join(src + [str(WT)])
    return env


COPIES = CFG.changelog_forbidden or ("CHANGELOG.md",)
BASE = CFG.branch
SECTIONS = ("added", "changed", "deprecated", "removed", "fixed", "security")


def unreleased_entries(text):
    """{section: [entry, ...]} under '## [Unreleased]'; an entry is a '- ' line plus its indented lines."""
    out, section, lines = {}, None, text.split("\n")
    if "## [Unreleased]" not in lines:
        return out
    for line in lines[lines.index("## [Unreleased]") + 1:]:
        if line.startswith("## "):
            break
        if line.startswith("### "):
            section = line[4:].strip().lower()
        elif line.startswith("- ") and section:
            out.setdefault(section, []).append(line)
        elif line.startswith("  ") and out.get(section):
            out[section][-1] += "\n" + line
    return out


def move_changelog_entries(issue):
    """Move the PR's own new CHANGELOG bullets into changes/<issue>.<section>.md and commit (base branch check #855)."""
    if not CFG.fragment_dir or not (WT / "scripts/changelog.py").exists() or branch.startswith(("release/", "changelog/")):
        return
    if not run("git", "diff", "--name-only", main, "HEAD", "--", *COPIES).stdout.strip():
        return
    diff = run("git", "diff", "-U0", main, "HEAD", "--", COPIES[0]).stdout
    texts = [run("git", "show", f"HEAD:{c}").stdout for c in COPIES]
    if texts[0] != texts[1]:
        sys.exit(f"STOP: #{pr}'s two changelog copies differ; move its entry by hand")
    before = unreleased_entries(run("git", "show", f"{main}:{COPIES[0]}").stdout)
    after = unreleased_entries(texts[0])
    added = {s: [e for e in es if e not in before.get(s, [])] for s, es in after.items()}
    added = {s: es for s, es in added.items() if es}
    plus = [ln[1:] for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    minus = [ln for ln in diff.splitlines() if ln.startswith("-") and not ln.startswith("---")]
    moved = [ln for es in added.values() for e in es for ln in e.split("\n")]
    extra = [ln for ln in plus if ln.strip() and not ln.startswith("### ") and ln not in moved]
    if minus or extra or not added or set(added) - set(SECTIONS):
        sys.exit(f"STOP: #{pr}'s changelog edit is not only new entries under known headings "
                 f"(removed {len(minus)} lines, {len(extra)} other lines, sections {sorted(added)}); move it by hand")
    for s, es in added.items():
        f = WT / CFG.fragment_dir / f"{issue}.{s}.md"
        if f.exists():
            sys.exit(f"STOP: changes/{f.name} already exists; move #{pr}'s entry by hand")
        f.write_text("\n".join(es) + "\n", encoding="utf-8")
    run("git", "restore", "--source", main, "--", *COPIES)
    run("git", "add", "--", "changes", *COPIES)
    run("git", "commit", "-q", "-m", f"docs(changelog): move this PR's entry to changes/ (#{issue})")
    # The check compares commits (base..HEAD), so it runs after the commit. A failure stops before any push.
    chk = run(str(PY), "scripts/changelog.py", "check", "--diff-base", main, "--branch", branch,
              check=False, env=check_env())
    if chk.returncode:
        sys.exit(f"STOP: changelog check after the move (local commit only, nothing pushed): "
                 f"{(chk.stderr or chk.stdout)[-400:]}")
    print(f"#{pr}: moved {len(moved)} changelog lines to changes/{issue}.<section>.md ({', '.join(added)})")


try:
    info = json.loads(github.run(["pr", "view", pr, "-R", R, "--json",
                                  "headRefName,headRefOid,state,baseRefName,closingIssuesReferences"],
                                 check=True).stdout)
except github.Limited as lim:  # GitHub paused this account: the chain reads RESULT and retries after `until`
    print(f"RESULT: {lim.result()}")
    sys.exit(github.EX_LIMITED)
except github.GitHubError as err:
    sys.exit(f"STOP: gh pr view {pr} failed: {str(err)[:300]}")
branch, head = info["headRefName"], info["headRefOid"]
if info["state"] != "OPEN" or info["baseRefName"] != BASE:
    sys.exit(f"STOP: #{pr} is {info['state']} against {info['baseRefName']}")
run(
    "git", "fetch", "-q", "origin",
    f"+refs/heads/{BASE}:refs/remotes/origin/{BASE}",
    f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
)
remote = run("git", "rev-parse", f"origin/{branch}").stdout.strip()
if remote != head:
    sys.exit(f"STOP: branch {branch} is at {remote[:8]}, PR says {head[:8]}")
main = run("git", "rev-parse", f"origin/{BASE}").stdout.strip()

cur = run("git", "rev-parse", "HEAD").stdout.strip()
parents = run("git", "rev-list", "--parents", "-n1", "HEAD").stdout.split()[1:]
resumed = parents == [head, main]  # a hand-resolved merge of this exact pair
anc = lambda a: run("git", "merge-base", "--is-ancestor", a, "HEAD", check=False).returncode == 0
if not resumed and cur != head and anc(head) and anc(main):
    sys.exit(f"STOP: HEAD {cur[:8]} already holds #{pr} + {BASE} plus local commits; push or drop them by hand first")
if not resumed:
    if run("git", "status", "--porcelain", check=False).stdout.strip():
        sys.exit("STOP: train worktree is dirty; finish or abort the open merge first")
    run("git", "checkout", "-q", "--detach", head)
    if run("git", "merge-base", "--is-ancestor", main, head, check=False).returncode == 0:
        print(f"#{pr} already contains origin/{BASE} {main[:8]}")
    else:
        m = run("git", "merge", "--no-edit", "-m", f"Merge origin/{BASE} into {branch}", f"origin/{BASE}", check=False)
        if m.returncode:
            files = run("git", "diff", "--name-only", "--diff-filter=U").stdout.split()
            print(f"CONFLICT #{pr} in: {' '.join(files)}")
            if not set(files) <= set(COPIES):
                sys.exit(2)
            fix = run(sys.executable, str(pathlib.Path(__file__).with_name("changelog_merge.py")), str(WT), check=False)
            print(fix.stdout.strip() or fix.stderr[-300:])
            if fix.returncode or run("git", "diff", "--name-only", "--diff-filter=U").stdout.strip():
                sys.exit(2)
            run("git", "commit", "-q", "--no-edit")
refs = info.get("closingIssuesReferences") or []
move_changelog_entries(refs[0]["number"] if refs else pr)
new = run("git", "rev-parse", "HEAD").stdout.strip()

changed = run("git", "diff", "--name-only", f"{main}...HEAD").stdout.split()
pys = [f for f in changed if f.endswith(".py") and (WT / f).exists()]
tests = [f for f in pys if pathlib.Path(f).name.startswith("test_") and "/tmux/" not in f]
src = [str(p) for g in CFG.src_globs for p in sorted(WT.glob(g))]
env = dict(config.child_env(), PYTHONPATH=os.pathsep.join(src + [str(WT)]), **CFG.agent_env)
if CFG.import_guard:
    where = dev_run("python", "-c", "import " + CFG.import_guard + "; print(" + CFG.import_guard + ".__file__)", env=env).stdout.strip()
    if not where.startswith(str(WT)):
        sys.exit(f"STOP: tests would import {where}, not the train worktree")
bad = []


def configured_checks():
    """[[merge_checks]] from the config: each runs once in the merged worktree when a changed file matches."""
    for c in CFG.merge_checks:
        files = [f for f in changed if (WT / f).exists() and any(fnmatch.fnmatch(f, m) or fnmatch.fnmatch(pathlib.Path(f).name, m) for m in c["match"])]
        if not files:
            continue
        if c["name"] == "python-suite":
            # The full suite runs in required CI after the fold is pushed. Locally, run only test scripts
            # changed by this PR; source-only changes must not pay for the whole suite on every fold.
            test_files = list(dict.fromkeys(pathlib.Path(f) for f in files
                                            if pathlib.Path(f).name.startswith("test_")
                                            and pathlib.Path(f).suffix == ".py"))
            if not test_files:
                print("python-suite: full suite deferred to CI")
                continue
            known_slow = json.loads(os.environ.get("PR_CHAIN_KNOWN_SLOW") or "{}")
            for path in [f for f in test_files if str(f) in known_slow]:
                since = known_slow[str(path)]
                print(f"python-suite: {path} not run: {BASE} alone timed out on it here at {since}; left to required CI")
                print(json.dumps({"stage": "fold-main-red", "test": str(path), "first": "not run",
                                  "main": f"not run: timed out here at {since}"}))
                test_files.remove(path)
        if c["name"] == "python-suite":
            # One run per changed test file. A cmd with {files} runs with that file; any other cmd is a
            # whole-suite command (the suite belongs to required CI), so each file runs as a standalone script.

            def command_for(path, check_config=c):
                test_arg = f"./{path}"
                if any("{files}" in arg for arg in check_config["cmd"]):
                    return [arg.replace("{wt}", str(WT)).replace("{files}", test_arg)
                            for arg in check_config["cmd"]]
                return ["python", "-B", test_arg]

            def captured(exc):
                output = exc.stdout or b""
                return output.decode(errors="replace") if isinstance(output, bytes) else output

            def red_on_main(path, check_config=c):
                """How the merged main alone fails this test on this host, or "" when it passes or has no such test."""
                if run("git", "cat-file", "-e", f"{main}:{path}", check=False).returncode:
                    return ""
                run("git", "checkout", "-q", "-f", "--detach", main)
                try:
                    with host_check_slot(check_config["name"]) as slot_fd:
                        alone = dev_run(*command_for(path), check=False, pass_fds=(slot_fd,), env=env,
                                        timeout=check_config["timeout"], merge_output=True)
                    return f"exit {alone.returncode}" if alone.returncode else ""
                except subprocess.TimeoutExpired:
                    return f"timed out after {round(check_config['timeout'])} s"
                finally:
                    run("git", "checkout", "-q", "-f", "--detach", new)

            def left_to_ci(path, first, on_main):
                """Record it. True when the time budget is used up, so the tests after it go to required CI as well."""
                print(f"python-suite: {path} fails on {BASE} {main[:8]} alone too; left to required CI")
                print(json.dumps({"stage": "fold-main-red", "test": str(path), "first": first, "main": on_main}))
                if time.monotonic() < suite_deadline:
                    return False
                if path != test_files[-1]:
                    print("python-suite: remaining changed tests deferred to CI")
                return True

            suite_deadline = time.monotonic() + c["timeout"]
            if not any("{files}" in arg for arg in c["cmd"]):
                print("python-suite: cmd has no {files}; running each changed test file as a standalone script")
            for path in test_files:
                display = f"./{path}"
                remaining = suite_deadline - time.monotonic()
                if remaining <= 0:
                    bad.append(f"python-suite: fold is blocked by its time budget before running {display}")
                    bad.append(json.dumps({"stage": "fold-test-result", "test": str(path), "result": "timeout",
                                           "first": "not run: fold time budget used up", "retry": "not run"}))
                    break
                slot_wait_started = time.monotonic()
                try:
                    with host_check_slot(c["name"]) as slot_fd:
                        suite_deadline += time.monotonic() - slot_wait_started
                        remaining = suite_deadline - time.monotonic()
                        first = dev_run(*command_for(path), check=False, pass_fds=(slot_fd,), env=env,
                                        timeout=remaining,
                                        merge_output=True)
                    first_output = first.stdout.strip()
                    first_code = first.returncode
                except subprocess.TimeoutExpired as exc:
                    first_output = captured(exc).strip()
                    first_code = 124
                if first_code == 0:
                    print("python-suite:", first_output.splitlines()[-1] if first_output else f"{path} passed")
                    continue
                first_marker = f"FAILED {display} exit {first_code}"
                # A timeout is compared with main first: on a slow host a second full-length run proves nothing (#781).
                on_main = red_on_main(path) if first_code == 124 else ""
                if on_main:
                    if left_to_ci(path, first_marker, on_main):
                        break
                    continue
                # The isolated retry gets a fresh timeout even when the first run used the suite budget.
                retry_remaining = c["timeout"]
                if retry_remaining <= 0:
                    bad.append(f"python-suite: {first_marker}\n{first_output[-600:]}\n"
                               f"Rerun {display}: not run, the fold time budget ran out first")
                    bad.append(json.dumps({"stage": "fold-test-result", "test": str(path), "result": "timeout",
                                           "first": first_marker, "retry": "not run: fold time budget used up"}))
                    continue
                try:
                    slot_wait_started = time.monotonic()
                    with host_check_slot(c["name"]) as slot_fd:
                        suite_deadline += time.monotonic() - slot_wait_started
                        retry_remaining = c["timeout"]
                        retry = dev_run(*command_for(path), check=False, pass_fds=(slot_fd,), env=env,
                                        timeout=retry_remaining,
                                        merge_output=True)
                    retry_output = retry.stdout.strip()
                    retry_timeout = retry.returncode == 124
                    retry_code = retry.returncode
                    retry_marker = retry_output.splitlines()[-1] if retry_output else f"exit {retry_code}"
                except subprocess.TimeoutExpired as exc:
                    retry_output = captured(exc).strip()
                    retry_timeout = True
                    retry_code = 124
                    retry_marker = f"timed out after {round(retry_remaining)} s"
                    if retry_remaining < c["timeout"]:
                        # Must match chain/chain_steps.py FOLD_BUDGET_CUT: the budget, not the test, stopped this rerun.
                        retry_marker += "; cut short by the fold time budget"

                if retry_code == 0:
                    print(json.dumps({"stage": "fold-flake", "test": f"./{path}", "first": first_marker,
                                      "retry": retry_marker}))
                    if time.monotonic() >= suite_deadline:
                        if path != test_files[-1]:
                            print("python-suite: remaining changed tests deferred to CI after isolated retry")
                        break
                    continue

                on_main = red_on_main(path) if first_code != 124 else ""
                if on_main:
                    if left_to_ci(path, first_marker, on_main):
                        break
                    continue

                # The retry decides: a timed-out first run that then fails for real is a failure, not a timeout.
                result = "timeout" if retry_timeout else "failed"
                bad.append(f"python-suite: {first_marker}\n{first_output[-600:]}\nRerun {display}: {retry_marker}\n"
                           f"{retry_output[-600:]}")
                bad.append(json.dumps({"stage": "fold-test-result", "test": str(path), "result": result,
                                       "first": first_marker, "retry": retry_marker}))
                if time.monotonic() >= suite_deadline:
                    break
            continue
        cmd = [a for x in c["cmd"] for a in (files if x == "{files}" else [x.replace("{wt}", str(WT))])]
        try:
            with host_check_slot(c["name"]) as slot_fd:
                t = dev_run(*cmd, check=False, pass_fds=(slot_fd,), env=env, timeout=c["timeout"],
                            merge_output=True)
        except subprocess.TimeoutExpired as exc:
            output = exc.stdout or b""
            out = output.decode(errors="replace") if isinstance(output, bytes) else output
            bad.append(f"{c['name']}: {out[-1500:]}\n{c['name']}: timed out after {c['timeout']} s")
            continue
        out = t.stdout.strip()
        print(f"{c['name']}:", out.splitlines()[-1] if out else f"exit {t.returncode}")
        if t.returncode:
            # The documented standalone Python suite reports its failed file on its last line.
            markers = [m for line in out.splitlines() if (m := re.fullmatch(r"FAILED ([\w./-]+\.py) exit (\d+)", line))]
            if (c["name"] == "python-suite" and markers and out.splitlines()[-1] == markers[-1].group(0)
                    and int(markers[-1].group(2)) == t.returncode):
                paths = list(dict.fromkeys(pathlib.Path(m.group(1)) for m in markers))
                if all(not path.is_absolute() and (WT / path).resolve().is_relative_to(WT.resolve())
                       and (WT / path).is_file() for path in paths):
                    retry_bad = []
                    with host_check_slot(c["name"]) as slot_fd:
                        deadline = time.monotonic() + c["timeout"]
                        for path in paths:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                retry_bad.append(f"Rerun {path}: retry time budget exhausted")
                                continue
                            try:
                                retry = dev_run("python", "-B", str(path), check=False, pass_fds=(slot_fd,), env=env,
                                                timeout=remaining, merge_output=True)
                            except subprocess.TimeoutExpired as exc:
                                output = exc.stdout or b""
                                again = output.decode(errors="replace") if isinstance(output, bytes) else output
                                retry_bad.append(f"Rerun {path}: {again[-600:]}\nRerun timed out")
                                continue
                            again = retry.stdout.strip()
                            if retry.returncode:
                                retry_bad.append(f"Rerun {path}:\n{again[-600:]}\nRerun exit {retry.returncode}")
                            else:
                                first = next(m.group(0) for m in markers if pathlib.Path(m.group(1)) == path)
                                print(json.dumps({"stage": "fold-flake", "test": str(path), "first": first,
                                                  "retry": again.splitlines()[-1] if again else "exit 0"}))
                    if not retry_bad:
                        continue
                    bad.append(f"{c['name']}: {out[-600:]}\n" + "\n".join(retry_bad))
                    continue
            bad.append(f"{c['name']}: " + out[-1500:] + f"\n{c['name']}: exit {t.returncode}")


if CFG.merge_checks:
    configured_checks()
    pys, tests = [], []  # the configured checks replace the Python default
if pys:
    # Same rule set as CI's standards-check (ci.yml): the base may carry style warnings, so a full ruff run stops on noise.
    with host_check_slot("ruff") as slot_fd:
        lint = dev_run("python", "-m", "ruff", "check", "--select", "E9,F63,F7,F82", *pys,
                       check=False, pass_fds=(slot_fd,), env=check_env())
    if lint.returncode:
        bad.append("ruff: " + lint.stdout[-400:])
# One pytest call per import root: two test folders can both be packages whose top name is `tests`,
# so collecting them in one process fails with "No module named ...".
groups = {}
for f in tests:
    d = (WT / f).parent
    while (d / "__init__.py").exists():
        d = d.parent
    groups.setdefault(str(d), []).append(f)
for part in groups.values():
    with host_check_slot("pytest") as slot_fd:
        t = dev_run("python", "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *part,
                    check=False, pass_fds=(slot_fd,), env=env, timeout=900)
    print("pytest:", t.stdout.strip().splitlines()[-1] if t.stdout.strip() else t.stderr[-300:])
    # pytest exits 5 when no test ran, e.g. after a module-level skip.
    if t.returncode not in (0, 5):
        bad.append("pytest: " + t.stdout[-1500:])
print(f"#{pr} {branch}: {head[:8]} + {BASE} {main[:8]} -> {new[:8]}; {len(changed)} files, "
      + (f"checks {', '.join(c['name'] for c in CFG.merge_checks)}" if CFG.merge_checks else f"ruff on {len(pys)}, tests {len(tests)}"))
if bad:
    print("\n".join(bad))
    sys.exit(3)
if push and new != head:
    run("git", "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    print(f"pushed {new}")
print(json.dumps({"pr": pr, "branch": branch, "old": head, "base": main, "new": new}))
