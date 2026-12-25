"""A pull request that falls behind its base while land_pr.py waits is reported as drift, so the land step folds the
base in again instead of parking the pull request.

land_pr.py had three exits for a pull request that is BEHIND or DIRTY and only one of them used the words the land
step looks for. The other two ("STOP: BEHIND ...; not green" and "is no longer ready to merge (BEHIND, ...)") ended
the run as LAND-STOPPED, and a parked LAND-STOPPED pull request wakes only on a new push or a pull request update.
The fake gh here turns the pull request BEHIND after the approval, at once or after one CLEAN reading. land_pr.py runs
under a virtual clock. Scratch dir, fake gh first on PATH, no network."""
import atexit
import importlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

import fixture_config

root = pathlib.Path(__file__).resolve().parents[2]
tmp = pathlib.Path(tempfile.mkdtemp(prefix="land-drift--prc"))
atexit.register(shutil.rmtree, tmp, True)
CHECKS = ("ci/tests", "ci/standards-check")
fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


# land_pr.py polls every 15 s and gives up 300 s after it starts waiting. This shim runs it on a virtual clock:
# sleep() only advances the clock; the total slept seconds are written to $CLOCK_OUT.
# Only land_pr.py's own sleeps are virtual. subprocess also calls time.sleep while it reaps a gh child started with
# a timeout (a busy wait of 0.5 to 50 ms steps); on a loaded host that loop spins many times, and counting it as
# polling failed this test although land_pr polled no more than before.
CLOCK_SHIM = """
import json, os, runpy, sys, time
now, slept = [1_800_000_000.0], [0.0]
real_sleep, land = time.sleep, os.path.realpath(sys.argv[1])
def fake_sleep(seconds):
    if os.path.realpath(sys._getframe(1).f_code.co_filename) != land:
        return real_sleep(seconds)
    now[0] += seconds
    slept[0] += seconds
time.time = lambda: now[0]
time.sleep = fake_sleep
# The shared landing publisher needs a live claim from the shared authority; this test is about the wait loop.
root = os.path.dirname(os.path.dirname(os.path.dirname(land)))
sys.path.insert(0, os.path.join(root, "chain"))
import shared_landing
shared_landing.publisher_from_context = lambda *args, **kwargs: None
sys.argv = sys.argv[1:]  # land_pr.py reads its arguments from sys.argv[1:]
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
finally:
    open(os.environ["CLOCK_OUT"], "w").write(json.dumps(slept[0]))
"""

# A fake gh: OPEN/BLOCKED until the approval; after it, CLEAN for the first $CLEAN_VIEWS readings, then BEHIND.
FAKE_GH = "#!" + sys.executable + "\n" + r'''
import json, os, sys
d = os.environ["FAKE_GH"]; a = sys.argv[1:]
w = json.load(open(d + "/world.json"))
open(d + "/calls.jsonl", "a").write(json.dumps(a) + "\n")
approved = os.path.exists(d + "/approved")
if a[:2] == ["auth", "token"]:
    print("tok")
elif a[0] == "api" and "/rules/branches/" in a[1]:
    print(json.dumps([{"type": "required_status_checks", "parameters": {"required_status_checks":
        [{"context": c} for c in ("ci/tests", "ci/standards-check")]}}]))
elif a[0] == "api" and "/protection/required_status_checks" in a[1]:
    print(json.dumps({"contexts": [], "checks": []}))
elif a[0] == "api" and "check-runs?check_name=dod/ready-for-review" in a[1]:
    print(json.dumps({"check_runs": []}))
elif a[:2] == ["pr", "view"]:
    pr = dict(w["pr"])
    if approved:
        seen = len(open(d + "/views").read()) if os.path.exists(d + "/views") else 0
        open(d + "/views", "a").write("x")
        pr.update(isDraft=False, reviewDecision="APPROVED",
                  mergeStateStatus="CLEAN" if seen < int(os.environ["CLEAN_VIEWS"]) else "BEHIND")
    print(json.dumps(pr))
elif a[:2] == ["pr", "review"]:
    open(d + "/approved", "w").close()
elif a[0] == "api" and "POST" in a and any(x.endswith("/reviews") for x in a):
    open(d + "/approved", "w").close(); print("{}")
elif a[0] == "api" and any(x.endswith("/reviews") for x in a):
    print(w["reviews"])
'''


def land_then_fall_behind(name, clean_views):
    """Run land_pr.py for one pull request that turns BEHIND after `clean_views` CLEAN readings past the approval."""
    fake = tmp / name
    fake.mkdir()
    (fake / "gh").write_text(FAKE_GH)
    (fake / "gh").chmod(0o755)
    head = "a" * 40
    pr = {"state": "OPEN", "isDraft": True, "author": {"login": "owner"}, "headRefOid": head,
          "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "BLOCKED",
          "reviewDecision": "REVIEW_REQUIRED", "mergedBy": None, "mergeCommit": None,
          "statusCheckRollup": [{"name": c, "conclusion": "SUCCESS"} for c in CHECKS]}
    (fake / "world.json").write_text(json.dumps({"pr": pr, "reviews": ""}))
    work, clock_out = tmp / (name + "-work"), tmp / (name + "-clock.json")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "GITHUB_", "KIT_", "PR_CHAIN_", "LAND_"))}
    env.update(PATH=f"{fake}{os.pathsep}{os.environ['PATH']}", FAKE_GH=str(fake), CLOCK_OUT=str(clock_out),
               KIT_REPO="owner/name", KIT_MERGER="bot", KIT_CHECKS=",".join(CHECKS), KIT_WORK=str(work),
               PR_CHAIN_CONFIG=fixture_config.path(), LAND_PAUSE="0", CLEAN_VIEWS=str(clean_views))
    land = str(root / "agent-kit/land/land_pr.py")
    p = subprocess.run([sys.executable, "-B", "-c", CLOCK_SHIM, land, "1", head, "bot", head, "rev"],
                       capture_output=True, text=True, env=env, timeout=300, check=False)  # catches a hang; a loaded runner needs over 60 s
    calls = [json.loads(x) for x in (fake / "calls.jsonl").read_text().splitlines()]
    return p.returncode, "LAND-FAILED: " + (p.stdout + p.stderr)[-200:], [c[1] for c in calls if c[:1] == ["pr"]]


sys.path.insert(0, str(root / "chain"))
chain_steps = importlib.import_module("chain_steps")  # the land step's own pattern for "the base moved"

for name, clean_views, where in (("at-once", 0, "while it waits for CLEAN"), ("later", 1, "while it waits for the merge bot")):
    rc, result, subcommands = land_then_fall_behind(name, clean_views)
    check(f"BEHIND {where}: land_pr stops without merging", (rc != 0, "merge" in subcommands), (True, False))
    check(f"BEHIND {where}: the stop names the pull request and BEHIND", "STOP: #1 is BEHIND" in result, True)
    check(f"BEHIND {where}: the land step reads it as a moved base", bool(chain_steps.LAND_DRIFT.search(result)), True)
for text, want in (("LAND-FAILED: STOP: #1 is DIRTY", True), ("LAND-FAILED: PR is not up to date with the base branch", True),
                   ("LAND-FAILED: STOP: #1 is no longer ready to merge (BLOCKED, CHANGES_REQUESTED)", False),
                   ("LAND-FAILED: STOP: required checks not green on aaaaaaaa: {'ci/tests': 'FAILURE'}", False)):
    check(f"pattern on {text[13:60]!r}", bool(chain_steps.LAND_DRIFT.search(text)), want)

print("\nFAILED: " + ", ".join(fails) if fails else "\nall land drift message checks passed")
sys.exit(1 if fails else 0)
