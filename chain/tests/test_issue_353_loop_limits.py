"""#353 loop: nothing starts while GitHub's block on this account lasts (not even `pick`); a child that exits 75, or
prints LIMITED, is a GitHub limit and not a crash; a build or resume slot that ends with no RESULT line twice in a row
waits 30 s, 60 s, ... (600 s at most) before it starts again, and a RESULT line clears that; the budget is read every
60 s and a failed read never stops the loop. The loop runs against a stub pr-chain and a fake gh: no GitHub."""
import fixture_config  # noqa: E402,I001
import atexit
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import types

ROOT = pathlib.Path(__file__).resolve().parents[2]
TOP = pathlib.Path(tempfile.mkdtemp(prefix="loop353--prc"))
atexit.register(shutil.rmtree, TOP, True)
os.environ["HOME"] = str(TOP / "home")  # a throwaway HOME: nothing is written under the real one
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TOP / "work")
os.environ["PR_CHAIN_STATE_DIR"] = str(TOP / "state")
os.environ.pop("GH_TOKEN", None)
os.environ.pop("GITHUB_TOKEN", None)  # login_for asks the fake gh `auth token`, as it does on a host
sys.path.insert(0, str(ROOT / "chain"))
import github


def load_loop():
    loader = importlib.machinery.SourceFileLoader("prloop353", str(ROOT / "bin/pr-chain-loop"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("prloop353", loader))
    loader.exec_module(mod)  # importing does not start the loop: main() runs only as a script
    return mod


loop = load_loop()
loop.UPDATE_ROOT = None  # no release check and no re-exec from inside the test
loop.chains_out = lambda: 0  # no `ps` read: nothing outside this test counts as a chain


class FakeGH:
    """The gh calls the guard makes: the token, the login and the free budget read."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, env=None, cwd=None, timeout=300, input=None):
        args = [str(a) for a in argv[1:]]
        self.calls.append(args)
        if args[:2] == ["auth", "token"]:
            return subprocess.CompletedProcess(argv, 0, "ghp_" + "A" * 36 + "\n", "")
        if args[:2] == ["api", "user"]:
            return subprocess.CompletedProcess(argv, 0, "chainbot\n", "")
        if args[:2] == ["api", "rate_limit"]:
            budget = {"remaining": 4000, "limit": 5000, "reset": int(time.time()) + 3000}
            return subprocess.CompletedProcess(argv, 0, json.dumps({"resources": {"core": budget, "graphql": budget}}), "")
        return subprocess.CompletedProcess(argv, 1, "", f"unexpected gh call {args}")


fake = FakeGH()
github.set_spawn(fake)

PICKS = TOP / "picks.txt"  # the stub pr-chain writes one line per `pick` it is asked for
PICK_STUB = TOP / "pick-stub.py"
PICK_STUB.write_text(f"import sys\nopen({str(PICKS)!r}, 'a').write('pick\\n')\nprint('7 1 x y z FREE')\n")
loop.CHAIN = str(PICK_STUB)


def new_work(name):
    """A fresh WORK folder for one part of the test; the loop keeps its health file and its STOP file there."""
    work = TOP / name
    work.mkdir()
    loop.WORK = work
    loop.STOP = work / "STOP"
    return work


def health():
    return json.loads((loop.WORK / "loop-slots.json").read_text())


def child(log, rc, text):
    """A finished child: its output appended to its run log after the position the loop recorded at its start."""
    log.parent.mkdir(parents=True, exist_ok=True)
    pos = log.stat().st_size if log.exists() else 0
    with open(log, "a") as fh:
        fh.write(text)
    return types.SimpleNamespace(returncode=rc), log, pos


def unblock():
    for f in (TOP / "state" / "gh-limit").glob("*.json"):
        f.unlink()


# (a) a GitHub block stops every start: pick, run, auto and resume, and says so once per block.
new_work("a-block")
t0 = time.time()
github.Guard(github.login_for()).trip("graphql", "secondary", t0 + 120, "t")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    until = loop.start_pause()
    loop.start_pause()  # a second look inside the same block
    free = loop.pick_free()
assert abs(until - (t0 + 120)) < 2, (until, t0)  # says no, and reports when the block ends
assert free == [] and not PICKS.exists(), "pick ran during a GitHub block"
said = [line for line in buf.getvalue().splitlines() if "GitHub paused" in line]
end = time.strftime("%H:%M:%S", time.localtime(until))
assert len(said) == 1 and said[0].endswith(f"GitHub paused until {end}; starting nothing"), said
unblock()
assert loop.start_pause() == 0 and loop.pick_free() == [7] and PICKS.exists(), "no start after the block ended"

# (b) a slot that ends with no RESULT line twice in a row waits 30 s, then 60 s; a clean RESULT clears it.
work = new_work("b-backoff")
run = work / "logs" / "run-build1.log"
assert [loop.backoff_secs(n) for n in (1, 2, 3, 4)] == [0, 30, 60, 120], "backoff steps"
assert loop.backoff_secs(10) == 600, "backoff is capped at 600 s"
last = "boom ghp_" + "C" * 36 + " " + "z" * 250
loop.slot_ended("build1", *child(run, 0, "[10:00:01] crash\n"))
assert loop.backoff_until("build1") <= time.time() + 1, "the first no-RESULT end waits nothing"
loop.slot_ended("build1", *child(run, 1, "[10:00:02] crash\n" + last + "\n"))
h = health()["build1"]
assert h["no_result_streak"] == 2 and set(h) == {"no_result_streak", "last_error", "next_start"}, h
assert 28 < h["next_start"] - time.time() <= 30.5, h
assert h["last_error"] == github.scrub(last)[:200] and "ghp_" not in h["last_error"] and len(h["last_error"]) <= 200, h
loop.slot_ended("build1", *child(run, 0, "[10:00:03] crash\n"))
h = health()["build1"]
assert h["no_result_streak"] == 3 and 58 < h["next_start"] - time.time() <= 60.5, h
loop.slot_ended("build1", *child(run, 0, "RESULT: READY\n"))
h = health()["build1"]
assert h["no_result_streak"] == 0 and loop.backoff_until("build1") <= time.time() + 1, h

# (c) a child that exits 75, or prints LIMITED, is a GitHub limit: it is noted, and it is not a crash.
work = new_work("c-limit")
run = work / "logs" / "run-build1.log"
loop.slot_ended("build1", *child(run, 0, "[10:00:04] crash\n"))  # one real crash: streak 1
noted = io.StringIO()
with contextlib.redirect_stdout(noted):
    loop.slot_ended("build1", *child(run, 75, "GitHub rate limit: paused until 12:00:00 (graphql, secondary)\n"))
    loop.slot_ended("build1", *child(run, 1, f"RESULT: LIMITED until={int(time.time()) + 60}\n"))
assert health()["build1"]["no_result_streak"] == 1 and loop.backoff_until("build1") <= time.time() + 1, health()
assert noted.getvalue().count("stopped by a GitHub rate limit") == 2, noted.getvalue()

# (d) the budget read every minute is free, and a failed read never stops the loop.
new_work("d-budget")
real_rate_limit = github.rate_limit


def gh_cannot_start(env=None):
    raise OSError("gh could not start")


github.rate_limit = gh_cannot_start
try:
    with contextlib.redirect_stdout(io.StringIO()):
        loop.poll_budget()  # must not raise
finally:
    github.rate_limit = real_rate_limit
loop.poll_budget()
assert github.Guard(github.login_for()).state()["graphql"]["limit"] == 5000, "budgets were not recorded"

# (e) the loop itself: during a block one lap starts nothing, reads the budget, and naps 60 s at most.
work = new_work("e-loop")
PICKS.unlink(missing_ok=True)
github.Guard(github.login_for()).trip("graphql", "secondary", time.time() + 120, "t")
naps = []
loop.nap = lambda secs: (naps.append(secs), loop.STOP.touch())  # one lap, then the STOP file ends the loop
calls_before = len(fake.calls)
out = io.StringIO()
loop.config.SHARED_CONFIG = {"workflow": {}}  # the loop only runs from a configuration folder (#458)
with contextlib.redirect_stdout(out):
    loop.main()
assert naps and 0 < naps[0] <= 60, naps
assert not PICKS.exists() and not (work / "logs" / "resume.log").exists(), "a start ran during a GitHub block"
assert out.getvalue().count("GitHub paused until") == 1, out.getvalue()
assert ["api", "rate_limit"] in fake.calls[calls_before:], "the first lap did not read the budget"

print("all #353 loop limit checks passed")
