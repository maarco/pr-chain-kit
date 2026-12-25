"""Issue #44: land falls back to the merger when the approver cannot post a status."""
import atexit
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parents[2]
tmp = pathlib.Path(tempfile.mkdtemp(prefix="issue-44--prc"))
atexit.register(shutil.rmtree, tmp, True)
CHECKS = ("ci/tests", "ci/standards-check")
HEAD = "a" * 40

FAKE_GH = "#!" + sys.executable + "\n" + r'''
import json, os, sys
d = os.environ["FAKE_GH"]; a = sys.argv[1:]
w = json.load(open(d + "/world.json"))
user = os.environ.get("GH_TOKEN", "")
open(d + "/calls.jsonl", "a").write(json.dumps({"args": a, "user": user}) + "\n")
if a[:2] == ["auth", "token"]:
    print(a[a.index("--user") + 1])
elif a[0] == "api" and "/rules/branches/" in a[1]:
    print(json.dumps([{"type": "required_status_checks", "parameters": {"required_status_checks":
        [{"context": c} for c in ("ci/tests", "ci/standards-check")]}}]))
elif a[0] == "api" and "/protection/required_status_checks" in a[1]:
    print(json.dumps({"contexts": [], "checks": []}))
elif a[:2] == ["pr", "view"]:
    pr = dict(w["pr"])
    if os.path.exists(d + "/merged"):
        pr.update(state="MERGED", mergeStateStatus="UNKNOWN", mergedBy={"login": "merger"}, mergeCommit={"oid": "e" * 40})
    print(json.dumps(pr))
elif a[0] == "api" and "POST" in a and any(x.endswith("/statuses/" + "a" * 40) for x in a):
    if user == w.get("fail_status_for"):
        print("gh: Not Found (HTTP " + str(w.get("status_code", 404)) + ")", file=sys.stderr)
        sys.exit(1)
    print("{}")
elif a[0] == "api" and any(x.endswith("/reviews") for x in a):
    print(w["reviews"])
elif a[:2] == ["pr", "review"]:
    open(d + "/approved", "w").close()
elif a[:2] == ["pr", "merge"]:
    open(d + "/merged", "w").close()
'''

# Only land_pr.py's own sleeps are virtual: subprocess's busy wait while it reaps a gh child sleeps for real.
CLOCK_SHIM = r'''
import os, runpy, sys, time
now = [1_800_000_000.0]
real_sleep, land = time.sleep, os.path.realpath(sys.argv[1])
def fake_sleep(seconds):
    if os.path.realpath(sys._getframe(1).f_code.co_filename) != land:
        return real_sleep(seconds)
    now[0] += 300
time.time = lambda: now[0]
time.sleep = fake_sleep
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
'''


def run_land(fail_status_for=None, status_code=404):
    fake = tmp / "fakegh"
    fake.mkdir(exist_ok=True)
    (fake / "gh").write_text(FAKE_GH)
    (fake / "gh").chmod(0o755)
    (fake / "calls.jsonl").write_text("")
    (fake / "approved").unlink(missing_ok=True)
    (fake / "merged").unlink(missing_ok=True)
    pr = {"state": "OPEN", "isDraft": False, "author": {"login": "owner"}, "headRefOid": HEAD,
          "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "", "mergedBy": None,
          "mergeCommit": None, "statusCheckRollup": [{"name": c, "conclusion": "SUCCESS"} for c in CHECKS]}
    (fake / "world.json").write_text(json.dumps({"pr": pr, "reviews": "", "fail_status_for": fail_status_for,
                                                  "status_code": status_code}))
    work = tmp / ("work-" + (fail_status_for or "success"))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "GITHUB_", "KIT_", "PR_CHAIN_", "LAND_"))}
    env.update(PATH=f"{fake}{os.pathsep}{os.environ['PATH']}", FAKE_GH=str(fake), KIT_REPO="owner/name",
               KIT_MERGER="merger", KIT_CHECKS=",".join(CHECKS), KIT_WORK=str(work), LAND_PAUSE="0")
    land = str(root / "agent-kit/land/land_pr.py")
    p = subprocess.run([sys.executable, "-B", "-c", CLOCK_SHIM, land, "1", HEAD, "approver", HEAD, "reviewer"],
                       check=False, capture_output=True, text=True, env=env, timeout=300)  # catches a hang; a loaded runner needs over 60 s
    calls = [json.loads(line) for line in (fake / "calls.jsonl").read_text().splitlines()]
    return p.returncode, p.stdout + p.stderr, calls


def check(name, actual, expected):
    if actual != expected:
        print(f"FAIL {name}: got {actual!r}, want {expected!r}")
        return False
    print(f"ok   {name}")
    return True


fails = []
for code in (403, 404):
    rc, out, calls = run_land("approver", code)
    statuses = [c["user"] for c in calls if c["args"][0] == "api" and any("/statuses/" in x for x in c["args"])]
    approvals = [c["user"] for c in calls if c["args"][:2] == ["pr", "review"]]
    merges = [c["user"] for c in calls if c["args"][:2] == ["pr", "merge"]]
    fails += [not check(f"HTTP {code}: completes land", rc, 0),
              not check(f"HTTP {code}: retries status as merger after approver refusal", statuses,
                        ["approver", "merger"]),
              not check(f"HTTP {code}: approver approves and merger merges", (approvals, merges), (["approver"], ["merger"])),
              not check(f"HTTP {code}: names status poster", "review/independent posted as merger" in out, True)]
rc, out, calls = run_land()
statuses = [c["user"] for c in calls if c["args"][0] == "api" and any("/statuses/" in x for x in c["args"])]
fails += [not check("success: approver posts status", statuses, ["approver"]),
          not check("success: merger does not post duplicate status", "review/independent posted as merger" in out, False)]

print("\nFAILED: issue #44 status fallback checks" if any(fails) else "\nall issue #44 land status checks passed")
sys.exit(1 if any(fails) else 0)
