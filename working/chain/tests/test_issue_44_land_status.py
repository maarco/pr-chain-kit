"""Issue #44: fall back to the merger when the approver cannot post a commit status."""
import fixture_config  # noqa: E402,I001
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
APPROVER, MERGER = "reviewer", "owner"
HEAD = "a" * 40
fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


# Only land_pr.py's own sleeps are virtual: subprocess's busy wait while it reaps a gh child sleeps for real.
CLOCK_SHIM = """
import os, runpy, sys, time
now = [1_800_000_000.0]
real_sleep, land = time.sleep, os.path.realpath(sys.argv[1])
def fake_sleep(seconds):
    if os.path.realpath(sys._getframe(1).f_code.co_filename) != land:
        return real_sleep(seconds)
    now[0] += seconds
time.time = lambda: now[0]
time.sleep = fake_sleep
# The shared landing publisher needs a live claim from the shared authority; this test is about the status fallback.
root = os.path.dirname(os.path.dirname(os.path.dirname(land)))
sys.path.insert(0, os.path.join(root, "chain"))
import shared_landing
shared_landing.publisher_from_context = lambda *args, **kwargs: None
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""

FAKE_GH = "#!" + sys.executable + "\n" + r'''
import json, os, sys
d, a = os.environ["FAKE_GH"], sys.argv[1:]
token = os.environ.get("GH_TOKEN", "")
user = {"approver-token": "reviewer", "merger-token": "owner"}.get(token, "unknown")
open(d + "/calls.jsonl", "a").write(json.dumps({"user": user, "args": a}) + "\n")
if a[:3] == ["auth", "token", "--user"]:
    print({"reviewer": "approver-token", "owner": "merger-token"}.get(a[3], ""))
elif a[0] == "api" and "/rules/branches/" in a[1]:
    print(json.dumps([{"type": "required_status_checks", "parameters": {"required_status_checks":
        [{"context": c} for c in ("ci/tests", "ci/standards-check")]}}]))
elif a[0] == "api" and "/protection/required_status_checks" in a[1]:
    print(json.dumps({"contexts": [], "checks": []}))
elif a[:2] == ["pr", "view"]:
    w = json.load(open(d + "/world.json")); pr = dict(w["pr"])
    if os.path.exists(d + "/approved"):
        pr["reviewDecision"] = "APPROVED"
    if os.path.exists(d + "/merged"):
        pr.update(state="MERGED", mergeStateStatus="UNKNOWN", reviewDecision="APPROVED",
                  mergedBy={"login": "owner"}, mergeCommit={"oid": "e" * 40})
    print(json.dumps(pr))
elif a[:2] == ["pr", "review"]:
    open(d + "/approved", "w").close()
elif a[:2] == ["pr", "merge"]:
    open(d + "/merged", "w").close()
elif a[0] == "api" and "POST" in a and any(x.endswith("/statuses/" + "a" * 40) for x in a):
    mode = json.load(open(d + "/world.json"))["status"]
    if user == "reviewer" and mode in ("404", "422"):
        print("gh: " + ("Not Found (HTTP 404)" if mode == "404" else "Validation Failed (HTTP 422)"), file=sys.stderr)
        sys.exit(1)
    print("{}")
elif a[0] == "api" and any(x.endswith("/reviews") for x in a):
    print("")
'''


def land(status):
    fake = tmp / status
    fake.mkdir()
    (fake / "gh").write_text(FAKE_GH)
    (fake / "gh").chmod(0o755)
    pr = {"state": "OPEN", "isDraft": False, "author": {"login": "contributor"}, "headRefOid": HEAD,
          "baseRefOid": "b" * 40, "baseRefName": "main", "mergeStateStatus": "CLEAN", "reviewDecision": "REVIEW_REQUIRED",
          "mergedBy": None, "mergeCommit": None,
          "statusCheckRollup": [{"name": c, "conclusion": "SUCCESS"} for c in CHECKS]}
    (fake / "world.json").write_text(json.dumps({"pr": pr, "status": status}))
    work = fake / "work"
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GH_", "GITHUB_", "KIT_", "PR_CHAIN_", "LAND_"))}
    env.update(PATH=f"{fake}{os.pathsep}{os.environ['PATH']}", FAKE_GH=str(fake), KIT_REPO="owner/name",
               KIT_MERGER=MERGER, KIT_CHECKS=",".join(CHECKS), KIT_WORK=str(work),
               PR_CHAIN_CONFIG=fixture_config.path(), LAND_PAUSE="0")
    script = str(root / "agent-kit/land/land_pr.py")
    p = subprocess.run([sys.executable, "-B", "-c", CLOCK_SHIM, script, "1", HEAD, APPROVER, HEAD, "rev"],
                       check=False, capture_output=True, text=True, env=env, timeout=300)  # catches a hang; a loaded runner needs over 60 s
    calls = [json.loads(x) for x in (fake / "calls.jsonl").read_text().splitlines()]
    return p.returncode, p.stdout + p.stderr, calls


def status_attempt_users(calls):
    return [c["user"] for c in calls if c["args"][:1] == ["api"] and "POST" in c["args"]
            and any(x.endswith("/statuses/" + HEAD) for x in c["args"])]


rc, out, calls = land("404")
check("case A: 404 falls back and lands", rc, 0)
check("case A: approver fails then merger posts status", status_attempt_users(calls), [APPROVER, MERGER])
check("case A: approval is performed by approver",
      [(c["user"], c["args"][1] if len(c["args"]) > 1 else "") for c in calls
       if c["args"][:2] == ["pr", "review"]], [(APPROVER, "review")])
check("case A: merge is performed by merger",
      [(c["user"], c["args"][1]) for c in calls if c["args"][:2] == ["pr", "merge"]], [(MERGER, "merge")])
check("case A: status poster is reported", f"review/independent posted as {MERGER}" in out, True)

rc, out, calls = land("ok")
check("case B: approver status succeeds and land exits 0", rc, 0)
check("case B: approver posts and merger does not post status", status_attempt_users(calls), [APPROVER])
check("case B: status poster is reported", f"review/independent posted as {APPROVER}" in out, True)

rc, out, calls = land("422")
check("case C: other status error stops with existing message", rc != 0 and "STOP: gh api -X failed" in out, True)
check("case C: no merge after other status error",
      any(c["args"][:2] == ["pr", "merge"] for c in calls), False)

print("\nFAILED: " + ", ".join(fails) if fails else "\nall issue #44 checks passed")
sys.exit(1 if fails else 0)
