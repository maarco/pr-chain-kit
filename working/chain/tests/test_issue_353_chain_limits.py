"""#353: bin/pr-chain reads GitHub through chain/github.py. Its hot reads come from conditional REST answers in the shapes
the chain always read, and a rate-limit block stops a pr-chain process with `RESULT: LIMITED until=<epoch>` and exit 75
without starting gh."""
import fixture_config  # noqa: E402,I001
import hashlib
import importlib
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import types

ROOT = pathlib.Path(__file__).resolve().parents[2]
STATE = tempfile.mkdtemp(prefix="gh353-chain-state-")
os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), PR_CHAIN_STATE_DIR=STATE,
                  KIT_WORK=tempfile.mkdtemp(prefix="gh353-chain-work-"), GH_TOKEN="ghp_" + "C" * 36)
os.environ.pop("PR_CHAIN_DRY", None)
sys.path.insert(0, str(ROOT / "chain"))
github = importlib.import_module("github")

loader = importlib.machinery.SourceFileLoader("prchain353", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain353", loader))
loader.exec_module(pc)
assert pc.github is github
REPO = pc.REPO
SHA = "e" * 40
calls = []
ROUTES = {}


def route(path, body, status=200, etag=None):
    ROUTES[path] = (status, body, etag)


def fake(argv, env=None, cwd=None, timeout=300, input=None):
    a = [str(x) for x in argv[1:]]
    calls.append(a)
    def ok(out):
        return subprocess.CompletedProcess(argv, 0, out, "")
    if a[:2] == ["api", "user"]:
        return ok("chainbot\n")
    if a[:2] == ["api", "rate_limit"]:
        return ok(json.dumps({"resources": {}}))
    if a[:2] == ["api", "graphql"]:
        return ok(json.dumps({"data": {"repository": {"pullRequests": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [{"number": 7, "reviewDecision": "APPROVED", "mergeStateStatus": "DIRTY",
                       "closingIssuesReferences": {"nodes": [{"number": 3}]}}]}}}}))
    if a[:2] == ["pr", "view"]:
        return ok(json.dumps({"closingIssuesReferences": [{"number": 3}], "reviewDecision": "APPROVED"}))
    if a[:2] == ["api", "-i"] or (a[:1] == ["api"] and "-i" in a):
        status, body, etag = ROUTES[a[-1]]
        head = f"HTTP/2.0 {status} OK\r\nx-ratelimit-remaining: 4000\r\nx-ratelimit-limit: 5000\r\n"
        head += f"etag: {etag}\r\n" if etag else ""
        return subprocess.CompletedProcess(argv, 0 if status == 200 else 1, head + "\r\n" + json.dumps(body), "")
    raise AssertionError(f"unexpected gh call {a}")


github.set_spawn(fake)


def pr_row(n, sha, **detail):  # detail: fields only the one-PR endpoint has (mergeable_state)
    return {"number": n, "title": "Fix the thing", "body": None, "state": "open", "draft": False,
            "user": {"login": "owner"}, "labels": [{"name": "human-approved"}],
            "head": {"ref": "fix/x", "sha": sha, "repo": {"full_name": REPO}},
            "base": {"ref": "main", "repo": {"full_name": REPO}}, "updated_at": "2026-12-09T01:02:03Z",
            "merged_at": None, "closed_at": None, **detail}


route(f"repos/{REPO}/pulls?state=open&per_page=100", [pr_row(7, SHA)], etag='"list"')
route(f"repos/{REPO}/pulls/7", pr_row(7, SHA, mergeable_state="clean"), etag='"seven"')
route(f"repos/{REPO}/pulls/7/files?per_page=100", [{"filename": "src/app.py", "additions": 4, "deletions": 2}])
route(f"repos/{REPO}/issues?state=open&per_page=100",
      [{"number": 3, "title": "Bug", "state": "open", "labels": [{"name": "priority/p1"}], "assignees": []},
       {"number": 7, "title": "the PR", "state": "open", "labels": [], "assignees": [], "pull_request": {}}])
route(f"repos/{REPO}/commits/{SHA}/check-runs?per_page=100", {"total_count": 2, "check_runs": [
    {"name": "ci/tests", "status": "completed", "conclusion": "failure", "started_at": "2026-12-09T01:00:00Z", "id": 1,
     "html_url": f"https://github.com/{REPO}/actions/runs/99/job/1"},
    {"name": "ci/standards-check", "status": "in_progress", "conclusion": None, "started_at": "2026-12-09T01:00:00Z",
     "id": 2}]})
route(f"repos/{REPO}/commits/{SHA}/status?per_page=100", {"total_count": 0, "statuses": []})

# 1. list_prs: every field pick and rank read, in the shape `gh pr list --json` gave.
prs = pc.list_prs()
want = {
    "number", "title", "isDraft", "headRefName", "headRefOid", "mergeStateStatus", "author", "isCrossRepository",
    "additions", "deletions", "files", "body", "labels", "closingIssuesReferences", "baseRefName",
}
assert want <= set(prs[0]), want - set(prs[0])
p = prs[0]
assert p["files"] == [{"path": "src/app.py", "additions": 4, "deletions": 2}] and p["additions"] == 4
assert p["mergeStateStatus"] == "DIRTY" and p["closingIssuesReferences"] == [{"number": 3}] and p["body"] == ""
assert pc.linked_issues(p) == {3}
issues = pc.open_issues()
assert [i["number"] for i in issues] == [3], "a PR was listed as an issue"

# 2. pr_info: REST plus the two GraphQL-only fields.
info = pc.pr_info(7)
assert info["state"] == "OPEN" and info["headRefOid"] == SHA and info["mergeStateStatus"] == "CLEAN"
assert info["reviewDecision"] == "APPROVED" and info["closingIssuesReferences"] == [{"number": 3}]
assert info["files"][0]["path"] == "src/app.py" and info["isCrossRepository"] is False
assert pc.pr_state(7) == "OPEN"
assert pc.pr_updated(7) == 1796778123, pc.pr_updated(7)

# 3. CI reads from check runs: a red required check is red, a running one keeps the PR pending.
red = pc.ci_red(7, SHA)
assert [c["name"] for c in red] == ["ci/tests"], red
assert pc.ci_red(7, "f" * 40) == [], "another head's checks were read as this head's"
info = pc.pr_checks(7)
assert pc.kit.check_results(info["statusCheckRollup"]).get("ci/standards-check") in (None, "IN_PROGRESS", "PENDING")

# 4. A block: gh is not started, reads raise Limited (not an Exception), unknown-is-safe lookups answer None.
for r in github.RESOURCES:
    github.Guard("chainbot").trip(r, "secondary", time.time() + 300, "test")
n = len(calls)
assert pc.sh("gh", "pr", "view", "7", "-R", REPO, "--json", "state").returncode == github.EX_LIMITED  # a read: rate-limit guard
try:  # a write goes to the shared publisher first: with no verified owner it is refused and gh is not started
    pc.sh("gh", "pr", "comment", "7", "--body", "x")
    raise AssertionError("a GitHub write ran with no verified shared resource")
except RuntimeError as exc:
    assert "no verified shared resource owns this GitHub write" in str(exc), exc
owner = types.SimpleNamespace(kind="pr", supervisor=None, generation=1, run_id="run-353", publisher=object(),
                              resource=types.SimpleNamespace(repository=REPO),
                              authority=types.SimpleNamespace(verify=lambda *_: True))
prev_owner = pc.SHARED_OWNER
pc.SHARED_OWNER = owner  # a verified owner: the write reaches the rate-limit guard, which stops it before gh starts
try:
    pc.sh("gh", "pr", "comment", "7", "-R", REPO, "--body", "x")
    raise AssertionError("a GitHub write ran under a block with a verified owner")
except github.Limited as lim:  # Limited is not an Exception, so the publisher's handler lets it reach the caller
    assert pc.TRANSIENT_WHY.search(str(lim)), "a limit would count as a retry"
finally:
    pc.SHARED_OWNER = prev_owner
try:
    pc.gh_json("pr", "view", "7", "-R", REPO, "--json", "state")
    raise AssertionError("no Limited")
except github.Limited as lim:
    assert pc.TRANSIENT_WHY.search(str(lim)), "a limit would count as a retry"
assert pc.pr_state(8) is None and pc.live_head(8) is None
assert len(calls) == n, calls[n:]
assert any("paused until" in line for line in pc.github_lines()), pc.github_lines()

# 5. A whole process: `pr-chain pick` under a block prints RESULT: LIMITED and exits 75; gh never starts.
bindir = pathlib.Path(tempfile.mkdtemp(prefix="gh353-bin-"))
marker = bindir / "gh-started"
(bindir / "gh").write_text(f"#!/bin/sh\necho \"$@\" >> {marker}\nexit 1\n")
(bindir / "gh").chmod(0o755)
token = "ghp_" + "D" * 36
pathlib.Path(STATE, "logins.json").write_text(json.dumps({hashlib.sha256(token.encode()).hexdigest()[:16]: "procbot"}))
for r in github.RESOURCES:
    github.Guard("procbot").trip(r, "primary", time.time() + 600, "test")
env = dict(os.environ, GH_TOKEN=token, PATH=f"{bindir}:{os.environ['PATH']}")
proc = subprocess.run([sys.executable, "-B", str(ROOT / "bin/pr-chain"), "pick"], env=env, capture_output=True, text=True, check=False,
                      timeout=120)
assert proc.returncode == 75, (proc.returncode, proc.stdout[-400:], proc.stderr[-800:])
assert "RESULT: LIMITED until=" in proc.stdout, proc.stdout[-400:]
assert not marker.exists(), marker.read_text()

print("test_issue_353_chain_limits: ok")
