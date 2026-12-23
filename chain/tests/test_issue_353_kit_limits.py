"""#353 kit limits: while this account's GitHub budget is blocked, the kit's gh callers stop without starting gh.

In this process, merge_flow's gh helpers and permissions.run_doctor raise github.Limited or report it, and a stub gh
records every request, so a blocked call that reached gh would show up. The land_pr.py, worktree-janitor and
merge_flow.py --land children cannot share the stub; they read the same guard files and must print
"RESULT: LIMITED until=<epoch>" and exit 75. A gh that always fails sits first on PATH, so a call that escapes the
guard fails loudly instead of reaching GitHub.
"""
import atexit
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

import fixture_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
STATE = tempfile.mkdtemp(prefix="gh353-kit-state-")
WORK = pathlib.Path(tempfile.mkdtemp(prefix="gh353-kit-work-"))
atexit.register(shutil.rmtree, STATE, True)
atexit.register(shutil.rmtree, WORK, True)
TOKEN = "ghp_" + "K" * 36  # fake: the stubs read it, nothing prints it
SHA = "a" * 40
os.environ.update(PR_CHAIN_STATE_DIR=STATE, GH_TOKEN=TOKEN, PR_CHAIN_CONFIG=fixture_config.path())  # no [tools] gh in the test settings: every child resolves gh from the PATH set below
sys.path.insert(0, str(ROOT / "chain"))
import github
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fixture_config
fixture_config.no_line()  # a block is answered at once here, not waited out (#731)
import merge_flow
import permissions

FAKE_BIN = WORK / "bin"
FAKE_BIN.mkdir()
GH_LOG = WORK / "gh-calls.log"
(FAKE_BIN / "gh").write_text(
    "#!/bin/sh\n"
    'echo "$*" >> "$FAKE_GH_LOG"\n'
    'if [ "$1 $2" = "auth token" ]; then printf "%s\\n" "$FAKE_TOKEN"; exit 0; fi\n'
    'echo "gh is stubbed in tests" >&2\n'
    "exit 1\n")
(FAKE_BIN / "gh").chmod(0o755)
os.environ["PATH"] = f"{FAKE_BIN}{os.pathsep}{os.environ['PATH']}"


class Stub:
    """Stands in for gh inside this process: answers the identity read, records every other call and answers []."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, env=None, cwd=None, timeout=300, input=None):
        args = [str(a) for a in argv[1:]]
        self.calls.append(args)
        if args[:2] == ["api", "user"]:
            return subprocess.CompletedProcess(argv, 0, "chainbot\n", "")
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    def requests(self):
        return [c for c in self.calls if c[:2] != ["api", "user"]]


def expect_limited(fn):
    try:
        fn()
    except github.Limited as lim:
        return lim
    except Exception as e:  # noqa: BLE001 - the point: a limit is not an ordinary error
        raise AssertionError(f"expected github.Limited, got {e!r}") from None
    raise AssertionError("no github.Limited raised")


def block():
    """Both budgets of this account blocked for two minutes, the way a GitHub limit answer leaves them."""
    login = github.login_for()
    for resource in ("graphql", "core"):
        github.Guard(login).trip(resource, "secondary", time.time() + 120, "t")


def unblock():
    for f in (pathlib.Path(STATE) / "gh-limit").glob("*.json"):
        f.unlink()


def child(script, *args, cwd=None):
    """Run one script as its own process, with the fake gh on PATH and the same guard folder."""
    env = dict(os.environ, FAKE_GH_LOG=str(GH_LOG), FAKE_TOKEN=TOKEN, KIT_REPO="o/r", KIT_WORK=str(WORK / "kit-work"))
    GH_LOG.write_text("")
    return subprocess.run([sys.executable, "-B", str(ROOT / script), *args], cwd=cwd, env=env,
                          capture_output=True, text=True, timeout=120, check=False)


def land_child(*args):
    """land_pr.py as its own process, with the shared publisher stubbed out, as test_issue_28 and test_issue_44 stub it in
    process. A config folder makes land_pr build a publisher from PR_CHAIN_LANDING_OWNERS, which only the chain sets."""
    env = dict(os.environ, FAKE_GH_LOG=str(GH_LOG), FAKE_TOKEN=TOKEN, KIT_REPO="o/r", KIT_WORK=str(WORK / "kit-work"))
    GH_LOG.write_text("")
    code = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); import shared_landing; "
            "shared_landing.publisher_from_context = lambda *a, **k: None; "
            "sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0], run_name='__main__')")
    return subprocess.run([sys.executable, "-B", "-c", code, str(ROOT / "chain"), str(ROOT / "agent-kit/land/land_pr.py"), *args],
                          env=env, capture_output=True, text=True, timeout=120, check=False)


def gh_requests():
    """Every gh start the child made, except the local token read `auth token`."""
    return [line for line in GH_LOG.read_text().splitlines() if not line.startswith("auth token")]


def assert_limit_result(proc):
    assert proc.returncode == 75 and re.search(r"^RESULT: LIMITED until=\d+$", proc.stdout, re.MULTILINE), \
        (proc.returncode, proc.stdout, proc.stderr)
    assert not gh_requests(), gh_requests()


stub = Stub()
github.set_spawn(stub)
block()

# In this process: the helpers stop on the block and no gh request starts.
expect_limited(lambda: merge_flow._gh("pr", "view", "5", "--repo", "o/r", "--json", "state"))
expect_limited(lambda: merge_flow._gh_open_prs("o/r"))
expect_limited(lambda: merge_flow._gh("api", "repos/o/r/pulls/5/reviews"))
result = permissions.run_doctor("o/r", printer=lambda line: None)
assert not result["ok"] and any("GitHub rate limit" in item for item in result["unverifiable"]), result
assert not stub.requests(), stub.calls
print("PASS in-process: merge_flow helpers and run_doctor stop on the block; no gh request started")

# Child processes: each prints the RESULT line and exits 75 before any gh request.
assert_limit_result(land_child("1", SHA, "approver", SHA, "reviewer"))
print("PASS child: agent-kit/land/land_pr.py prints RESULT: LIMITED and exits 75")
assert_limit_result(child("bin/worktree-janitor", "--repo", str(WORK), "--lock", str(WORK / "janitor.lock"),
                          "--index-dir", str(WORK / "idx")))
print("PASS child: bin/worktree-janitor prints RESULT: LIMITED and exits 75")
repo = WORK / "merge-repo"
repo.mkdir()
subprocess.run(["git", "init", "-q", str(repo)], check=True)
subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/o/r.git"], check=True)
assert_limit_result(child("chain/merge_flow.py", "--land", "5", cwd=repo))
print("PASS child: chain/merge_flow.py --land prints RESULT: LIMITED and exits 75")

# The block clears: the same helper call now starts gh exactly once (the control that the stub path works).
unblock()
stub.calls.clear()
assert merge_flow._gh("pr", "view", "5", "--repo", "o/r", "--json", "state") == "[]"
assert stub.requests() == [["pr", "view", "5", "--repo", "o/r", "--json", "state"]], stub.calls
print("PASS: after the block clears, the same call starts gh once")
print("PASS: kit limits")
