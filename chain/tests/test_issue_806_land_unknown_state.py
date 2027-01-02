"""UNKNOWN after the merge-bot wait is temporary while GitHub recalculates after a base move."""
import atexit
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

import fixture_config

root = pathlib.Path(__file__).resolve().parents[2]
tmp = pathlib.Path(tempfile.mkdtemp(prefix="land-unknown--prc"))
atexit.register(shutil.rmtree, tmp, True)
CHECKS = ("ci/tests", "ci/standards-check")
fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


CLOCK_SHIM = """
import json, os, runpy, sys, time
now = [0.0]
real_sleep, land = time.sleep, os.path.realpath(sys.argv[1])
def fake_sleep(seconds):
    if os.path.realpath(sys._getframe(1).f_code.co_filename) != land:
        return real_sleep(seconds)
    now[0] += seconds
    with open(os.environ["CLOCK_OUT"], "w") as fh:
        json.dump(now[0], fh)
time.time = lambda: now[0]
time.sleep = fake_sleep
root = os.path.dirname(os.path.dirname(os.path.dirname(land)))
sys.path.insert(0, os.path.join(root, "chain"))
import shared_landing
shared_landing.publisher_from_context = lambda *args, **kwargs: None
sys.argv = sys.argv[1:]
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
finally:
    with open(os.environ["CLOCK_OUT"], "w") as fh:
        json.dump(now[0], fh)
"""

FAKE_GH = "#!" + sys.executable + "\n" + r'''
import json, os, sys
folder, args = os.environ["FAKE_GH"], sys.argv[1:]
with open(folder + "/calls.jsonl", "a") as fh:
    fh.write(json.dumps(args) + "\n")
def clock():
    try:
        return json.load(open(os.environ["CLOCK_OUT"]))
    except (FileNotFoundError, json.JSONDecodeError):
        return 0
if args[:2] == ["auth", "token"]:
    print("tok")
elif args[0] == "api" and "/rules/branches/" in args[1]:
    print(json.dumps([{"type": "required_status_checks", "parameters": {"required_status_checks":
        [{"context": c} for c in ("ci/tests", "ci/standards-check")]}}]))
elif args[0] == "api" and "/protection/required_status_checks" in args[1]:
    print("{}")
elif args[0] == "api" and "/check-runs" in args[1]:
    check_runs = []
    if os.path.exists(folder + "/ready"):
        check_runs = [{"id": 1, "started_at": "2026-12-25T00:00:00Z", "conclusion": "success",
                       "output": {"summary": "ready check passed"}}]
    print(json.dumps({"check_runs": check_runs}))
elif args[:2] == ["pr", "view"]:
    world = json.load(open(folder + "/world.json"))
    pr = dict(world["pr"])
    seconds = clock()
    mode = os.environ["MODE"]
    if os.path.exists(folder + "/approved"):
        pr.update(isDraft=not os.path.exists(folder + "/ready"), reviewDecision="APPROVED")
        pr["mergeStateStatus"] = "CLEAN" if seconds < 240 else "UNKNOWN"
        if mode == "behind" and seconds >= 250:
            pr["mergeStateStatus"] = "BEHIND"
        elif mode == "dirty" and seconds >= 250:
            pr["mergeStateStatus"] = "DIRTY"
        elif mode == "clean" and seconds >= 245:
            pr["mergeStateStatus"] = "CLEAN"
        elif mode == "unstable" and seconds >= 245:
            pr["mergeStateStatus"] = "UNSTABLE"
        if mode == "head" and seconds >= 245:
            pr["headRefOid"] = "c" * 40
        elif mode == "closed" and seconds >= 245:
            pr["state"] = "CLOSED"
        elif mode == "merged" and seconds >= 245:
            pr.update(state="MERGED", mergedBy={"login": "bot"}, mergeCommit={"oid": "d" * 40})
    if os.path.exists(folder + "/direct-merged"):
        pr.update(state="MERGED", mergedBy={"login": "bot"}, mergeCommit={"oid": "e" * 40})
    print(json.dumps(pr))
elif args[:2] == ["pr", "review"]:
    open(folder + "/approved", "w").close()
elif args[:2] == ["pr", "ready"]:
    open(folder + "/ready", "w").close()
elif args[:2] == ["pr", "merge"]:
    open(folder + "/direct-merged", "w").close()
elif args[0] == "api" and "POST" in args:
    print("{}")
'''


def land(mode):
    fake = tmp / mode
    fake.mkdir()
    (fake / "gh").write_text(FAKE_GH)
    (fake / "gh").chmod(0o755)
    head = "a" * 40
    pr = {"state": "OPEN", "isDraft": True, "author": {"login": "owner"}, "headRefOid": head,
          "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "BLOCKED",
          "reviewDecision": "REVIEW_REQUIRED", "mergedBy": None, "mergeCommit": None,
          "statusCheckRollup": [{"name": c, "conclusion": "SUCCESS"} for c in CHECKS]}
    (fake / "world.json").write_text(json.dumps({"pr": pr}))
    work, clock_out = tmp / (mode + "-work"), tmp / (mode + "-clock.json")
    clock_out.write_text("0")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GH_", "GITHUB_", "KIT_", "PR_CHAIN_", "LAND_"))}
    env.update(PATH=f"{fake}{os.pathsep}{os.environ['PATH']}", FAKE_GH=str(fake), CLOCK_OUT=str(clock_out),
               KIT_REPO="owner/name", KIT_MERGE_BOT_WAIT="240", KIT_MERGER="bot", KIT_CHECKS=",".join(CHECKS), KIT_WORK=str(work),
               PR_CHAIN_CONFIG=fixture_config.path(), LAND_PAUSE="0", MODE=mode)
    land_script = str(root / "agent-kit/land/land_pr.py")
    proc = subprocess.run([sys.executable, "-B", "-c", CLOCK_SHIM, land_script, "1", head, "bot", head, "rev"],
                          capture_output=True, text=True, env=env, timeout=300, check=False)
    calls = [json.loads(line) for line in (fake / "calls.jsonl").read_text().splitlines()]
    return proc.returncode, proc.stdout + proc.stderr, calls, json.loads(clock_out.read_text())


for mode, state in (("behind", "BEHIND"), ("dirty", "DIRTY")):
    rc, output, calls, _ = land(mode)
    check(f"UNKNOWN then {state}: stop using the land-step status", f"STOP: #1 is {state}" in output, True)
    check(f"UNKNOWN then {state}: do not merge", any(c[:2] == ["pr", "merge"] for c in calls), False)
for mode in ("clean", "unstable"):
    rc, output, calls, _ = land(mode)
    check(f"UNKNOWN then {mode.upper()}: merge completes", rc == 0 and "MERGED by bot" in output, True)
    check(f"UNKNOWN then {mode.upper()}: direct merge path remains available",
          any(c[:2] == ["pr", "merge"] for c in calls), True)
rc, output, calls, seconds = land("unknown")
check("UNKNOWN for 120 seconds: retain the existing no-longer-ready stop",
      "no longer ready to merge (UNKNOWN, APPROVED)" in output, True)
check("UNKNOWN retry is capped at 120 seconds", seconds, 360)
for mode in ("head", "closed"):
    rc, output, calls, seconds = land(mode)
    check(f"{mode}: end UNKNOWN polling at the first changed state", seconds, 245)
    check(f"{mode}: never merge a changed or closed PR", any(c[:2] == ["pr", "merge"] for c in calls), False)
rc, output, calls, seconds = land("merged")
check("merged PR: end UNKNOWN polling and accept the bot merge", seconds, 245)
check("merged PR: recognize the merge without racing it",
      rc == 0 and "MERGED by bot" in output and not any(c[:2] == ["pr", "merge"] for c in calls), True)

print("\nFAILED: " + ", ".join(fails) if fails else "\nall landing UNKNOWN-state checks passed")
sys.exit(1 if fails else 0)
