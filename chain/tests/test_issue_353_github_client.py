"""#353: one GitHub client. Conditional reads cost nothing when nothing changed, a rate-limit answer blocks every later
call for that account and resource without starting gh, and nothing secret or patch-shaped reaches disk.

A fake GitHub stands in for `gh`: it answers `gh api -i <path>` with headers and ETags, honors If-None-Match with a
304, pages lists with Link headers, and can answer with primary or secondary limits."""
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
os.environ["PR_CHAIN_STATE_DIR"] = STATE = tempfile.mkdtemp(prefix="gh353-state-")
WORK = pathlib.Path(tempfile.mkdtemp(prefix="gh353-work-"))
os.environ.pop("PR_CHAIN_DRY", None)
os.environ["GH_TOKEN"] = "ghp_" + "A" * 36  # a fake token: it must never appear on disk
import github

TOKENS = {"ghp_" + "A" * 36: "chainbot", "ghp_" + "B" * 36: "mergebot"}


class FakeGitHub:
    def __init__(self):
        self.routes = {}  # path -> list of (status, headers, body) answered in turn; the last one repeats
        self.calls = []
        self.budget = {"core": {"remaining": 4000, "limit": 5000, "reset": int(time.time()) + 3000},
                       "graphql": {"remaining": 4000, "limit": 5000, "reset": int(time.time()) + 3000}}
        self.etags = {}
        self.subcommand = None  # (returncode, stderr) for any other gh subcommand

    def answer(self, path, status=200, body=None, headers=None, etag=None):
        self.routes.setdefault(path, []).append((status, headers or {}, body, etag))

    def __call__(self, argv, env=None, cwd=None, timeout=300, input=None):
        args = [str(a) for a in argv[1:]]
        self.calls.append(args)
        tok = (env or os.environ).get("GH_TOKEN")
        if args[:2] == ["auth", "token"]:
            return subprocess.CompletedProcess(argv, 0, "ghp_" + "A" * 36 + "\n", "")
        if args[:2] == ["api", "user"]:
            return subprocess.CompletedProcess(argv, 0, TOKENS.get(tok, "someone") + "\n", "")
        if args[:2] == ["api", "rate_limit"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"resources": self.budget}), "")
        if args[:2] == ["api", "-i"] or (args[:1] == ["api"] and "-i" in args):
            path = args[-1]
            inm = next((args[i + 1].split(": ", 1)[1] for i, a in enumerate(args) if a == "-H"
                        and args[i + 1].startswith("If-None-Match")), None)
            seq = self.routes[path]
            status, headers, body, etag = seq.pop(0) if len(seq) > 1 else seq[0]
            if status == 200 and etag and inm == etag:
                status, body = 304, None
            hdr = {"x-ratelimit-remaining": "3999", "x-ratelimit-limit": "5000",
                   "x-ratelimit-reset": str(int(time.time()) + 3000), "x-ratelimit-resource": "core", **headers}
            if etag and status in (200, 304):
                hdr["etag"] = etag
            reason = {200: "OK", 304: "Not Modified", 403: "Forbidden", 404: "Not Found", 429: "Too Many"}[status]
            text = f"HTTP/2.0 {status} {reason}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdr.items()) + "\r\n"
            text += json.dumps(body) if body is not None and status != 304 else ""
            err = "" if status == 200 else f"gh: {body.get('message', reason) if isinstance(body, dict) else reason} (HTTP {status})"
            return subprocess.CompletedProcess(argv, 0 if status == 200 else 1, text, err)
        if self.subcommand:
            rc, err = self.subcommand
            return subprocess.CompletedProcess(argv, rc, "", err)
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    def count(self, path):
        return sum(1 for c in self.calls if c and c[-1] == path)


def fresh():
    fake = FakeGitHub()
    github.set_spawn(fake)
    github._LOGIN_MEMO.clear()
    for f in pathlib.Path(STATE).glob("gh-limit/*.json"):
        f.unlink()
    return fake


def expect_limited(fn):
    try:
        fn()
    except github.Limited as lim:
        return lim
    except Exception as e:  # noqa: BLE001 - the point: a limit must not be an Exception
        raise AssertionError(f"Limited was caught as an ordinary exception: {e!r}") from None
    raise AssertionError("no Limited raised")


R = "o/r"
PRS = f"repos/{R}/pulls?state=open&per_page=100"


def pr_row(n, sha, fork=False, body="Fixes #3"):
    return {"number": n, "title": f"pr {n}", "body": body, "state": "open", "draft": False, "user": {"login": "chainbot"},
            "labels": [{"name": "bug"}], "head": {"ref": f"fix/{n}", "sha": sha,
                                                   "repo": {"full_name": "fork/r" if fork else R}},
            "base": {"ref": "main", "repo": {"full_name": R}}, "updated_at": "2026-12-09T00:00:00Z",
            "merged_at": None, "closed_at": None}


# 1. A second read of an unchanged list is a 304 served from the cache; inside max_age no request at all.
fake = fresh()
fake.answer(PRS, 200, [pr_row(7, "a" * 40)], etag='W/"one"')
c = github.Client(R, WORK)
first = c.get(PRS, max_age=0)
again = c.get(PRS, max_age=0)
assert first == again and fake.count(PRS) == 2, fake.calls
assert any("If-None-Match: W/\"one\"" in " ".join(x) for x in fake.calls), "the second read did not send the ETag"
c.get(PRS, max_age=60)
assert fake.count(PRS) == 2, "a read inside max_age went to GitHub"
g = github.Guard("chainbot").state()["core"]
assert g["not_modified"] == 1 and g["requests"] == 2, g

# 2. Field mapping: the shapes callers read (`path`, camelCase, upper-case states), a fork, an empty body.
fake = fresh()
fake.answer(PRS, 200, [pr_row(7, "a" * 40), pr_row(8, "b" * 40, fork=True, body=None)], etag='"p"')
fake.answer(f"repos/{R}/pulls/7/files?per_page=100", 200,
            [{"filename": "x.py", "additions": 3, "deletions": 1, "patch": "@@ -1 +1 @@ secret source"}])
fake.answer(f"repos/{R}/pulls/8/files?per_page=100", 200, [{"filename": "y.py", "additions": 2, "deletions": 0}])
fake.answer(f"repos/{R}/pulls/7", 200, dict(pr_row(7, "a" * 40), mergeable_state="dirty"), etag='"7"')
fake.answer(f"repos/{R}/pulls/8", 200, dict(pr_row(8, "b" * 40, fork=True), mergeable_state="clean"), etag='"8"')
rows = github.Client(R, WORK).prs(files=True, merge_state=True)
a, b = rows
assert a["files"] == [{"path": "x.py", "additions": 3, "deletions": 1}] and a["additions"] == 3, a["files"]
assert a["mergeStateStatus"] == "DIRTY" and b["mergeStateStatus"] == "CLEAN", (a, b)
assert a["isCrossRepository"] is False and b["isCrossRepository"] is True
assert b["body"] == "" and a["author"] == {"login": "chainbot"} and a["labels"] == [{"name": "bug"}]
assert a["headRefOid"] == "a" * 40 and a["state"] == "OPEN" and a["changedFiles"] == 1
github.Client(R, WORK).prs(files=True)
assert fake.count(f"repos/{R}/pulls/7/files?per_page=100") == 1, "a head SHA's files were read twice"

# 2b. Open PRs keep the creation timestamp needed by the shared scheduler's waiting-time rank.
fake = fresh()
opened = "2026-12-20T08:15:00Z"
aged_pr = pr_row(9, "9" * 40)
aged_pr["created_at"] = opened
fake.answer(PRS, 200, [aged_pr])
rows = github.Client(R, WORK).prs(max_age=0)
assert rows[0].get("createdAt") == opened, rows[0]

# 3. Checks: REST lowercase becomes GraphQL's upper-case names; a running check keeps None; statuses nest.
fake = fresh()
sha = "c" * 40
runs = [{"name": f"job{i}", "status": "completed", "conclusion": "success", "started_at": "2026-12-09T00:00:00Z",
         "completed_at": "2026-12-09T00:01:00Z", "id": i} for i in range(100)]
nxt = f"https://api.github.com/repos/{R}/commits/{sha}/check-runs?per_page=100&page=2"
fake.answer(f"repos/{R}/commits/{sha}/check-runs?per_page=100", 200, {"total_count": 101, "check_runs": runs},
            headers={"link": f'<{nxt}>; rel="next"'})
fake.answer(f"repos/{R}/commits/{sha}/check-runs?per_page=100&page=2", 200, {"total_count": 101, "check_runs": [
    {"name": "ci/tests", "status": "in_progress", "conclusion": None, "started_at": "2026-12-09T00:01:00Z", "id": 101}]})
fake.answer(f"repos/{R}/commits/{sha}/status?per_page=100", 200, {"state": "failure", "total_count": 1, "statuses": [
    {"context": "ci/security-scan", "state": "failure", "created_at": "2026-12-09T00:02:00Z"}]})
out = github.Client(R, WORK).checks(sha)
assert len(out) == 102, len(out)
assert out[0]["completedAt"] == "2026-12-09T00:01:00Z", out[0]
tests = next(x for x in out if x.get("name") == "ci/tests")
assert tests["status"] == "IN_PROGRESS" and tests["conclusion"] is None and tests["startedAt"], tests
scan = next(x for x in out if x.get("context") == "ci/security-scan")
assert scan["state"] == "FAILURE" and scan["createdAt"], scan
assert out[0]["conclusion"] == "SUCCESS"

# 3b. A queued run keeps its creation time so a newer same-name success wins.
fake = fresh()
sha = "e" * 40
fake.answer(f"repos/{R}/commits/{sha}/check-runs?per_page=100", 200, {"total_count": 2, "check_runs": [
    {"name": "ci", "status": "queued", "conclusion": None, "created_at": "2026-12-18T10:00:00Z",
     "started_at": None, "id": 101},
    {"name": "ci", "status": "completed", "conclusion": "success", "created_at": "2026-12-18T11:00:00Z",
     "started_at": "2026-12-18T11:01:00Z", "id": 102}]})
fake.answer(f"repos/{R}/commits/{sha}/status?per_page=100", 200, {"total_count": 0, "statuses": []})
rollup = github.Client(R, WORK).checks(sha)
assert rollup[0].get("createdAt") == "2026-12-18T10:00:00Z", rollup[0]

# 4. A short read never passes for a whole list: total_count larger than what was read raises.
fake = fresh()
fake.answer(f"repos/{R}/commits/{'d' * 40}/check-runs?per_page=100", 200, {"total_count": 150, "check_runs": runs})
fake.answer(f"repos/{R}/commits/{'d' * 40}/status?per_page=100", 200, {"total_count": 0, "statuses": []})
try:
    github.Client(R, WORK).checks("d" * 40)
    raise AssertionError("a partial check list was returned")
except github.GitHubError as e:
    assert "partial" in str(e)

# 4b. limit: the first N items like `gh --limit`, no error past them; a changed projection is a new cache key.
fake = fresh()
ISS = "repos/o/r4/issues?state=open&per_page=100"
nxt = "https://api.github.com/repos/o/r4/issues?state=open&per_page=100&page=2"
fake.answer(ISS, 200, [{"number": i, "title": "t", "state": "open", "user": {"login": "u"}} for i in range(100)],
            headers={"link": f'<{nxt}>; rel="next"'}, etag='"i1"')
got = github.Client("o/r4", WORK).issues(limit=50, max_pages=1)
assert len(got) == 50 and got[0]["author"] == {"login": "u"} and "createdAt" in got[0], got[0]
assert fake.count(nxt.split("/", 3)[3]) == 0, "read past the limit"
try:
    github.Client("o/r4", WORK).issues(max_pages=1)
    raise AssertionError("a capped list without a limit passed for a whole list")
except github.GitHubError:
    pass
assert github._shape_id(lambda b: [b, "x"]) != github._shape_id(lambda b: [b, "y"])

# 4c. Native blocker counts use a bounded, paginated query and distinguish open from closed dependencies.
fake = fresh()
responses = iter((
    {"data": {"repository": {"issues": {"pageInfo": {"hasNextPage": True, "endCursor": "cursor-1"},
                                             "nodes": [{"number": 671, "issueDependenciesSummary": {"blockedBy": 1}}]}}}},
    {"data": {"repository": {"issues": {"pageInfo": {"hasNextPage": False, "endCursor": None},
                                             "nodes": [{"number": 672, "issueDependenciesSummary": {"blockedBy": 0}}]}}}},
))
orig = fake.__call__
def fake_dependencies(argv, **kwargs):
    return subprocess.CompletedProcess(argv, 0, json.dumps(next(responses)), "") if "graphql" in argv \
        else orig(argv, **kwargs)
github.set_spawn(fake_dependencies)
counts = github.Client(R, WORK).issue_dependency_counts(max_pages=2, max_age=0)
assert counts == {671: 1, 672: 0}, counts
assert "issueDependenciesSummary{blockedBy}" in github.Client.ISSUE_DEPENDENCIES_QUERY

fake = fresh()
orig = fake.__call__
def failed_dependencies(argv, **kwargs):
    return subprocess.CompletedProcess(argv, 0, json.dumps({"errors": [{"message": "schema unavailable"}]}), "") \
        if "graphql" in argv else orig(argv, **kwargs)
github.set_spawn(failed_dependencies)
try:
    github.Client(R, WORK).issue_dependency_counts(max_pages=2, max_age=0)
    raise AssertionError("an unreadable dependency summary was treated as empty")
except github.GitHubError as exc:
    assert "dependency" in str(exc).lower(), exc

fake = fresh()
responses = iter(
    {"data": {"repository": {"issues": {
        "pageInfo": {"hasNextPage": page < 11, "endCursor": f"cursor-{page}" if page < 11 else None},
        "nodes": [{"number": page, "issueDependenciesSummary": {"blockedBy": 0}}],
    }}}}
    for page in range(1, 12)
)
orig = fake.__call__

def many_dependency_pages(argv, **kwargs):
    return subprocess.CompletedProcess(argv, 0, json.dumps(next(responses)), "") if "graphql" in argv \
        else orig(argv, **kwargs)


github.set_spawn(many_dependency_pages)
counts = github.Client(R, WORK).issue_dependency_counts(max_pages=11, max_age=0)
assert len(counts) == 11, counts

# 5. Primary limit from headers: blocked until GitHub's reset; later calls do not start gh.
fake = fresh()
reset = int(time.time()) + 900
fake.answer("repos/o/r/issues?state=open&per_page=100", 403, {"message": "API rate limit exceeded for user"},
            headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)})
lim = expect_limited(lambda: github.Client(R, WORK).issues())
assert lim.kind == "primary" and abs(lim.until - reset) < 2 and lim.resource == "core", (lim.kind, lim.until, reset)
n = len(fake.calls)
p = github.run(["api", "repos/o/r"])
assert p.returncode == github.EX_LIMITED and "rate limit" in p.stderr and len(fake.calls) == n, p
expect_limited(lambda: github.run(["api", "repos/o/r"], check=True))
assert len(fake.calls) == n, "a blocked call started gh"

# 6. A GraphQL block does not stop REST reads.
fake = fresh()
github.Guard("chainbot").trip("graphql", "secondary", time.time() + 300, "test")
fake.answer("repos/o/r/labels", 200, [])
github.Client(R, WORK).get("repos/o/r/labels", max_age=0)
assert fake.count("repos/o/r/labels") == 1, "REST read was blocked by a GraphQL block"
assert github.run(["pr", "list", "--json", "number"]).returncode == github.EX_LIMITED
assert github.run(["pr", "comment", "7", "--body", "x"]).returncode == github.EX_LIMITED, "unclassified spends either"

# 7. Secondary limit with Retry-After, then without: at least 60 s, doubling, never shortened.
fake = fresh()
fake.answer("repos/o/r/hooks", 403, {"message": "You have exceeded a secondary rate limit"},
            headers={"retry-after": "120", "x-ratelimit-remaining": "100"})
lim = expect_limited(lambda: github.Client(R, WORK).get("repos/o/r/hooks"))
assert lim.kind == "secondary" and 115 < lim.until - time.time() <= 121, lim.until - time.time()
fake = fresh()
fake.subcommand = (1, "GraphQL: You have exceeded a secondary rate limit. Please wait a few minutes before you try again.")
github.run(["pr", "edit", "7", "--add-label", "x"])
first = github.Guard("chainbot").state()
assert all(55 < d["blocked_until"] - time.time() <= 61 for d in first.values()), first
github.Guard("chainbot").trip("graphql", "secondary", None, "again")
assert github.Guard("chainbot").state()["graphql"]["blocked_until"] - time.time() > 110, "no doubling"
before = github.Guard("chainbot").state()["graphql"]["blocked_until"]
github.Guard("chainbot").trip("graphql", "secondary", time.time() + 5, "shorter")
assert github.Guard("chainbot").state()["graphql"]["blocked_until"] >= before, "a block was shortened"

# 8. GraphQL refusing while /rate_limit shows budget (seen live): treated as secondary, not ignored.
fake = fresh()
fake.subcommand = (1, "GraphQL: API rate limit already exceeded for user ID 1.")
p = github.run(["pr", "list", "--json", "number"])
assert p.returncode == github.EX_LIMITED
assert github.Guard("chainbot").state()["graphql"]["kind"] == "secondary"
assert github.Guard("chainbot").state()["core"].get("blocked_until", 0) < time.time(), "GraphQL limit blocked REST"

# 9. One account through an inherited and an explicit token: one guard; another account: its own guard.
fake = fresh()
tok_a, tok_b = "ghp_" + "A" * 36, "ghp_" + "B" * 36
assert github.login_for(None) == github.login_for({"GH_TOKEN": tok_a}) == "chainbot"
assert github.login_for(dict(os.environ, GH_TOKEN=tok_b)) == "mergebot"
github.Guard("chainbot").trip("core", "primary", time.time() + 600, "x")
assert github.run(["api", "repos/o/r"], env=dict(os.environ, GH_TOKEN=tok_b)).returncode == 0, "B blocked by A"

# 10. A cached answer for one account is never served to another.
fake = fresh()
fake.answer("repos/o/r/topics", 200, {"names": ["a"]}, etag='"t"')
github.Client(R, WORK).get("repos/o/r/topics")
github.Client(R, WORK, env=dict(os.environ, GH_TOKEN=tok_b)).get("repos/o/r/topics", max_age=600)
assert fake.count("repos/o/r/topics") == 2, "account B was served account A's cached answer"

# 11. pr_links: a blocked GraphQL query uses the last good answer; with none it raises, never returns {}.
fake = fresh()
fake.subcommand = None
links = {"data": {"repository": {"pullRequests": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [
    {"number": 7, "reviewDecision": "APPROVED", "closingIssuesReferences": {"nodes": [
        {"number": 3, "repository": {"nameWithOwner": "o/r"}},
        {"number": 4, "repository": {"nameWithOwner": "other/project"}},
    ]}}]}}}}
orig = fake.__call__
fake_links = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, json.dumps(links), "") \
    if "graphql" in argv else orig(argv, **kw)
github.set_spawn(fake_links)
got = github.Client(R, WORK).pr_links(max_age=0)
assert got[7]["closingIssuesReferences"] == [
    {"number": 3, "repository": "o/r"},
    {"number": 4, "repository": "other/project"},
] and got[7]["reviewDecision"] == "APPROVED"
assert "repository{nameWithOwner}" in github.Client.LINKS_QUERY
github.set_spawn(fake)
github.Guard("chainbot").trip("graphql", "secondary", time.time() + 300, "x")
assert github.Client(R, WORK).pr_links(max_age=0)[7]["reviewDecision"] == "APPROVED", "last good answer not used"
expect_limited(lambda: github.Client(R, WORK).pr_links(max_age=0, allow_stale=False))
expect_limited(lambda: github.Client("o/other", WORK).pr_links(max_age=0))

# 12. Corrupt guard file: blocked for a minute, then free; never forever.
fresh()
gl = pathlib.Path(STATE) / "gh-limit" / "chainbot.core.json"
gl.parent.mkdir(parents=True, exist_ok=True)
gl.write_text("{not json")
lim = expect_limited(lambda: github.Guard("chainbot").check("core"))
assert lim.until - time.time() <= github.CORRUPT_BLOCK + 1

# 13. Classification of gh commands by the budget they spend.
assert github.resource_of(["api", "-i", "-H", "If-None-Match: x", "repos/o/r/pulls"]) == "core"
assert github.resource_of(["api", "graphql", "-f", "query=x"]) == "graphql"
assert github.resource_of(["pr", "view", "7", "--json", "labels"]) == "graphql"
assert github.resource_of(["pr", "merge", "7"]) is None

# 14. Errors are scrubbed, and Limited is not an Exception (so `except Exception` cannot hide it).
fake = fresh()
fake.answer("repos/o/r/secret", 500, None)
fake.routes["repos/o/r/secret"] = [(404, {}, {"message": "token ghp_" + "Z" * 36 + " leaked"}, None)]
try:
    github.Client(R, WORK).get("repos/o/r/secret")
    raise AssertionError("no error")
except github.NotFound as e:
    assert "ghp_" not in str(e) and "[redacted]" in str(e), str(e)
assert not issubclass(github.Limited, Exception)
assert github.scrub("Bearer abcdefghijklmnopqrstuvwxyz password=hunter22hunter -----BEGIN RSA PRIVATE KEY-----\nx\n"
                    "-----END RSA PRIVATE KEY----- AKIAABCDEFGHIJKLMNOP") .count("[redacted]") == 4

# 15. Nothing secret or patch-shaped on disk; private modes.
leaks = []
for base in (pathlib.Path(STATE), WORK):
    for f in base.rglob("*"):
        mode = stat.S_IMODE(f.stat().st_mode)
        if f.is_dir():
            assert mode == 0o700, f"{f} is {oct(mode)}"
            continue
        assert mode == 0o600, f"{f} is {oct(mode)}"
        text = f.read_text(errors="replace")
        for needle in ("ghp_", "secret source", '"patch"'):
            if needle in text:
                leaks.append((str(f), needle))
assert not leaks, leaks

print("test_issue_353_github_client: ok")
