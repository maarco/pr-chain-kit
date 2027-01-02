"""Issue #105: landing follows effective required checks, not every red rollup entry."""

import atexit
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parents[2]
tmp = pathlib.Path(tempfile.mkdtemp(prefix="issue-105--prc"))
atexit.register(shutil.rmtree, tmp, True)
head = "a" * 40
base = "b" * 40
fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


# Only land_pr.py's own sleeps are virtual: subprocess's busy wait while it reaps a gh child sleeps for real.
clock_shim = """
import os, runpy, sys, time
now = [1_800_000_000.0]
real_sleep, land = time.sleep, os.path.realpath(sys.argv[1])
def fake_sleep(seconds):
    if os.path.realpath(sys._getframe(1).f_code.co_filename) != land:
        return real_sleep(seconds)
    now[0] += seconds
    if now[0] >= 1_800_000_240:
        open(os.path.join(os.environ["FAKE_GH"], "bot-wait-elapsed"), "a").close()
time.time = lambda: now[0]
time.sleep = fake_sleep
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
fake_gh = "#!" + sys.executable + "\n" + r'''
import json, os, sys
d, a = os.environ["FAKE_GH"], sys.argv[1:]
open(d + "/calls.jsonl", "a").write(json.dumps(a) + "\n")
if a[:3] == ["auth", "token", "--user"]:
    print("token")
elif a[0] == "api" and "/rules/branches/" in a[1]:
    world = json.load(open(d + "/world.json"))
    rules = [] if world["classic_required"] else [{"type": "required_status_checks", "parameters": {
        "required_status_checks": [{"context": "ci/tests", "app_id": None}]}}]
    print(json.dumps(rules))
elif a[0] == "api" and "/protection/required_status_checks" in a[1]:
    world = json.load(open(d + "/world.json"))
    contexts = ["ci/tests"] if world["classic_required"] else []
    print(json.dumps({"contexts": contexts, "checks": []}))
elif a[0] == "api" and a[1].startswith("repos/"):
    print(json.dumps([{"type": "required_status_checks", "parameters": {
        "required_status_checks": [{"context": "ci/tests", "app_id": None}]}}]))
elif a[:2] == ["pr", "view"]:
    world = json.load(open(d + "/world.json"))
    pr = dict(world["pr"])
    if world["required_red"]:
        pr["statusCheckRollup"][0]["conclusion"] = "FAILURE"
    if world["changes_after"] and os.path.exists(d + "/" + world["changes_after"]):
        if world["change"] == "red":
            pr["statusCheckRollup"][0]["conclusion"] = "FAILURE"
        elif world["change"] == "dismiss":
            pr["reviewDecision"] = "REVIEW_REQUIRED"
        else:
            # The API does not promise chronological order; the older green is listed last.
            pr["statusCheckRollup"].insert(0, {"name": "ci/tests", "conclusion": "SUCCESS",
                "startedAt": "2026-12-14T10:01:00Z", "detailsUrl": "https://example.com/new-run"})
    if os.path.exists(d + "/merged"):
        pr.update(state="MERGED", mergeStateStatus="UNKNOWN", mergedBy={"login": "bot"}, mergeCommit={"oid": "c" * 40})
    print(json.dumps(pr))
elif a[:2] == ["pr", "review"]:
    open(d + "/approved", "w").close()
elif a[:2] == ["pr", "merge"]:
    open(d + "/merged", "w").close()
elif a[0] == "api" and any(x.endswith("/reviews") for x in a):
    if "event=APPROVE" in a:
        open(d + "/approved", "w").close()
    print("")
else:
    print("{}")
'''


def land(required_red=False, required_result="SUCCESS", classic_required=False, approve_only=False, changes_after=None, change="red"):
    mode = "classic-required" if classic_required else "required-red" if required_red else "required-" + required_result.lower()
    fake = tmp / (f"{changes_after}-{change}" if changes_after else mode)
    fake.mkdir(exist_ok=True)
    gh = fake / "gh"
    gh.write_text(fake_gh)
    gh.chmod(0o755)
    (fake / "world.json").write_text(json.dumps({
        "required_red": required_red,
        "required_result": required_result,
        "classic_required": classic_required,
        "changes_after": changes_after,
        "change": change,
        "pr": {
            "state": "OPEN", "isDraft": False, "author": {"login": "contributor"},
            "headRefOid": head, "baseRefOid": base, "baseRefName": "main",
            "mergeStateStatus": "UNSTABLE", "reviewDecision": "APPROVED",
            "mergedBy": None, "mergeCommit": None,
            "statusCheckRollup": [
                {"name": "ci/tests", "conclusion": required_result, "startedAt": "2026-12-14T10:00:00Z",
                 "detailsUrl": "https://example.com/old-run"},
                {"name": "import-smoke", "conclusion": "FAILURE"},
                {"name": "voice-smoke", "conclusion": "SKIPPED"},
                {"name": "neutral-smoke", "conclusion": "NEUTRAL"},
            ],
        },
    }))
    work = fake / "work"
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GH_", "GITHUB_", "KIT_", "PR_CHAIN_", "LAND_"))}
    env.update(PATH=f"{fake}{os.pathsep}{os.environ['PATH']}", FAKE_GH=str(fake), KIT_MERGE_BOT_WAIT="240", KIT_REPO="owner/name",
               KIT_MERGER="bot", KIT_CHECKS="ci/tests", KIT_WORK=str(work), LAND_PAUSE="0")
    args = [sys.executable, "-B", "-c", clock_shim,
            str(root / "agent-kit/land/land_pr.py"), "1", head, "reviewer", head, "rev"]
    if approve_only:
        args.append("--approve-only")
    p = subprocess.run(args, check=False, capture_output=True, text=True, env=env, timeout=60)
    calls = [json.loads(line) for line in (fake / "calls.jsonl").read_text().splitlines()]
    log = work / "landings.jsonl"
    rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return p.returncode, p.stdout + p.stderr, calls, (fake / "merged").exists(), rows


rc, out, calls, merged, rows = land()
check("optional FAILURE with required SUCCESS lands", (rc, merged), (0, True))
check("optional red and skipped/neutral checks are not reported as required red", "not green: {'import-smoke'" in out, False)
check("optional FAILURE is reported in the land output for the ledger",
      "non-required checks red (not blocking): {'import-smoke': 'FAILURE'}" in out, True)
check("optional FAILURE is persisted in the landing ledger", rows[-1].get("optional_red_checks"),
      {"import-smoke": "FAILURE"})

for event, approve_only in (("bot-wait-elapsed", False), ("approved", True)):
    code, output, writes, landed, audit = land(approve_only=approve_only, changes_after=event)
    check(f"{event}: a required check that turned red stops landing",
          (code != 0, "ci/tests" in output and "not green" in output), (True, True))
    check(f"{event}: no merge request or successful landing record",
          (any(call[:2] == ["pr", "merge"] for call in writes), landed, audit), (False, False, []))

    code, output, writes, landed, audit = land(approve_only=approve_only, changes_after=event, change="rerun")
    check(f"{event}: the ledger links the newest passing run at the final check",
          (code, (audit[-1]["ci"] if audit else {})), (0, {"ci/tests": "https://example.com/new-run"}))

rc, out, calls, merged, rows = land(changes_after="bot-wait-elapsed", change="dismiss")
check("dismissed approval blocks direct merge", (rc != 0, merged, rows), (True, False, []))

rc, out, calls, merged, rows = land(required_red=True)
check("required FAILURE stops before approval or merge", (rc != 0, merged,
      any(call[:2] == ["pr", "review"] for call in calls)), (True, False, False))

for result in ("SKIPPED", "NEUTRAL"):
    rc, out, calls, merged, rows = land(required_result=result)
    check(f"required {result} is not treated as red", (rc, merged), (0, True))

for result in ("ACTION_REQUIRED", "STARTUP_FAILURE"):
    rc, out, calls, merged, rows = land(required_result=result)
    check(f"required {result} stops the final landing wait", (rc != 0, "ci/tests" in out, merged),
          (True, True, False))

rc, out, calls, merged, rows = land(required_red=True, classic_required=True, approve_only=True)
protection_read = any(call[0] == "api" and "/protection/required_status_checks" in call[1] for call in calls)
approval_post = any(call[:2] == ["api", "-X"] and "POST" in call
                    and any(arg.endswith("/reviews") for arg in call) for call in calls)
check("classic required FAILURE blocks before approval", (rc != 0, protection_read, approval_post),
      (True, True, False))

print("\nFAILED: " + ", ".join(fails) if fails else "\nall issue #105 checks passed")
sys.exit(1 if fails else 0)
