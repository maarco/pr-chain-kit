"""#353 board lane: the board's GitHub reads go through github.py, so a rate limit pauses them. No gh process starts while
the guard is blocked, the last good answer is served, no request ends in a 500 and no background thread dies, and
/api/state carries the pause for the page's line. A fake gh stands in for every gh start."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
os.environ.update(
    HOME=tempfile.mkdtemp(prefix="board353-home-"),
    PR_CHAIN_CONFIG=fixture_config.path(),
    KIT_WORK=tempfile.mkdtemp(prefix="board353-work-"),
    PR_CHAIN_STATE_DIR=tempfile.mkdtemp(prefix="board353-state-"),
    GH_TOKEN="ghp_" + "A" * 36,  # a fake token: it is never printed or written to disk
)
os.environ.pop("PR_CHAIN_DRY", None)
sys.path.insert(0, str(ROOT / "chain"))
import github

WORK = pathlib.Path(os.environ["KIT_WORK"])
STATE = pathlib.Path(os.environ["PR_CHAIN_STATE_DIR"])
SLUG = "example-org/example-repo"  # the slug in chain/tests/test-settings.json
SHA = "a" * 40
PULLS = f"repos/{SLUG}/pulls?state=open&per_page=100"
ISSUES = f"repos/{SLUG}/issues?state=open&per_page=100"


def load_board():
    """bin/pr-chain-board as a module; importing it must not start the server."""
    loader = importlib.machinery.SourceFileLoader("prchainboard353", str(ROOT / "bin/pr-chain-board"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchainboard353", loader))
    loader.exec_module(mod)
    return mod


board = load_board()


def rest_pr(n, sha):
    return {"number": n, "title": f"pr {n}", "body": "Fixes #3", "state": "open", "draft": False,
            "user": {"login": "chainbot"}, "labels": [{"name": "bug"}],
            "head": {"ref": f"fix/{n}", "sha": sha, "repo": {"full_name": SLUG}},
            "base": {"ref": "main", "repo": {"full_name": SLUG}}, "updated_at": "2026-12-09T00:00:00Z",
            "merged_at": None, "closed_at": None}


ROUTES = {
    PULLS: [rest_pr(7, SHA)],
    f"repos/{SLUG}/pulls/7/files?per_page=100": [{"filename": "x.py", "additions": 3, "deletions": 1}],
    f"repos/{SLUG}/pulls/7": dict(rest_pr(7, SHA), mergeable_state="dirty"),
    f"repos/{SLUG}/commits/{SHA}/check-runs?per_page=100": {"total_count": 1, "check_runs": [
        {"name": "ci/tests", "status": "completed", "conclusion": "success", "started_at": "2026-12-09T00:00:00Z",
         "html_url": "https://example.invalid/run/1", "id": 11}]},
    f"repos/{SLUG}/commits/{SHA}/status?per_page=100": {"total_count": 1, "statuses": [
        {"context": "ci/standards-check", "state": "pending", "created_at": "2026-12-09T00:00:00Z",
         "target_url": "https://example.invalid/status/1"}]},
    ISSUES: [{"number": 3, "title": "a bug", "state": "open", "labels": [{"name": "bug"}], "assignees": []}],
}


class FakeGh:
    """Stands in for every gh start: REST answers come from ROUTES, GraphQL from one fixed answer, anything else is
    empty. Every call is recorded. limit=True answers every REST read with a secondary rate limit."""

    def __init__(self, limit=False):
        self.limit, self.calls = limit, []

    def __call__(self, argv, env=None, cwd=None, timeout=300, input=None):
        args = [str(a) for a in argv[1:]]
        self.calls.append(args)
        if args[:2] == ["api", "user"]:
            return subprocess.CompletedProcess(argv, 0, "chainbot\n", "")
        if args[:2] == ["api", "graphql"]:
            node = {"number": 7, "reviewDecision": "APPROVED", "mergeStateStatus": "DIRTY",  # the list's merge state
                    "closingIssuesReferences": {"nodes": [{"number": 3}]}}
            page = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [node]}
            return subprocess.CompletedProcess(argv, 0, json.dumps({"data": {"repository": {"pullRequests": page}}}), "")
        if args[:2] == ["api", "-i"]:
            if self.limit:
                text = "HTTP/2.0 403 Forbidden\r\nretry-after: 60\r\n\r\n" + json.dumps({"message": "secondary rate limit"})
                return subprocess.CompletedProcess(argv, 1, text, "gh: secondary rate limit (HTTP 403)")
            text = "HTTP/2.0 200 OK\r\n\r\n" + json.dumps(ROUTES.get(args[-1], []))
            return subprocess.CompletedProcess(argv, 0, text, "")
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    def list_reads(self):
        return sum(1 for c in self.calls if c[-1:] == [PULLS])


def reset(fake):
    """A fresh fake gh, no guard blocks, no cached answers: each step starts from nothing."""
    github.set_spawn(fake)
    board.gh_cache.clear()
    board.gh_busy.clear()
    shutil.rmtree(WORK / "gh-cache", ignore_errors=True)
    for f in (STATE / "gh-limit").glob("*.json"):
        f.unlink()


def expect_limited(fn):
    try:
        fn()
    except github.Limited:
        return
    except Exception as e:  # noqa: BLE001 - the point: a limit must not come out as an ordinary error
        raise AssertionError(f"a limit was raised as an ordinary exception: {e!r}") from None
    raise AssertionError("no limit was raised")


# (a) the three timed lists read through the client and keep the board's row shape
fake = FakeGh()
reset(fake)
start = len(fake.calls)
rows = board.pr_rows("open")
assert len(rows) == 1 and rows[0]["number"] == 7, rows
assert rows[0]["additions"] == 3 and rows[0]["changedFiles"] == 1 and rows[0]["mergeStateStatus"] == "DIRTY", rows[0]
assert rows[0]["reviewDecision"] == "APPROVED" and rows[0]["closingIssuesReferences"] == [{"number": 3}], rows[0]
assert [c.get("name") or c.get("context") for c in rows[0]["statusCheckRollup"]] == ["ci/tests", "ci/standards-check"], rows[0]
listed = board.pr_list("open", fresh=True)["prs"][0]
assert (listed["n"], listed["add"], listed["files"], listed["merge"], listed["review"]) == (7, 3, 1, "DIRTY", "APPROVED"), listed
assert (listed["ok"], listed["wait"], listed["fail"]) == (1, 1, 0), listed
issues = board.issue_rows("open")
keep = ("number", "title", "state", "labels", "assignees")
assert [{k: i[k] for k in keep} for i in issues] == [
    {"number": 3, "title": "a bug", "state": "OPEN", "labels": [{"name": "bug"}], "assignees": []}], issues
# The spend index (`pr list --state all`, 10 min cache) stays on gh until part 2: REST has no closing refs for merged PRs.
moved = [c for c in fake.calls[start:] if (c[:2] == ["pr", "list"] and "all" not in c) or (c[:2] == ["issue", "list"] and "300" in c)]
assert not moved, f"a list still ran through gh: {moved}"
print("ok a: pr and issue lists read through the client, shapes kept")

# (b) a blocked guard: no gh process starts, the page's state carries the pause, the handlers answer without a 500
fake = FakeGh()
reset(fake)
until = time.time() + 120
guard = github.Guard(github.login_for())
guard.trip("core", "secondary", until, "t")
guard.trip("graphql", "secondary", until, "t")
before = len(fake.calls)
expect_limited(lambda: board.gh_fetch("probe", ["pr", "view", "7", "--json", "number"]))
expect_limited(lambda: board.gh_write(["pr", "edit", "7", "--add-label", "x"]))
expect_limited(lambda: board.pr_rows("open"))
assert fake.calls[before:] == [], f"a gh process started while the guard was blocked: {fake.calls[before:]}"
assert board.repo_view() == {"repo": SLUG, "issues": None, "prs": None}, "the repo header did not fall back to the name"
payload = board.state()
assert payload.get("github_paused_until", 0) >= until - 1, "state() does not carry github_paused_until"
server = board.BoardHTTPServer(("127.0.0.1", 0), board.H)
threading.Thread(target=server.serve_forever, daemon=True).start()
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
base = f"http://127.0.0.1:{server.server_address[1]}"
served = json.load(opener.open(base + "/api/state", timeout=20))
assert served.get("github_paused_until", 0) >= until - 1, "/api/state does not carry the pause"
served_issues = json.load(opener.open(base + "/api/issues?state=open", timeout=20))
assert "paused" in served_issues.get("error", ""), served_issues
server.shutdown()
assert fake.calls[before:] == [], f"an HTTP read started gh while blocked: {fake.calls[before:]}"
print("ok b: guard blocked, no gh start, state and API carry the pause, no 500")


# (c) a second list read inside a block makes no new list request
fake = FakeGh(limit=True)
reset(fake)
expect_limited(lambda: board.pr_rows("open"))
first = fake.list_reads()
expect_limited(lambda: board.pr_rows("open"))
assert first == 1 and fake.list_reads() == 1, (first, fake.calls)
print("ok c: second list read inside the block made no request")

# (d) a limit during a refresh serves the last good list, not an empty one
fake = FakeGh()
reset(fake)
good = board.pr_list("open", fresh=True)["prs"]
assert good and good[0]["n"] == 7, good
shutil.rmtree(WORK / "gh-cache", ignore_errors=True)  # the client's own disk cache must not answer for us
github.Guard(github.login_for()).trip("core", "secondary", time.time() + 120, "t")
kept = board.pr_list("open", fresh=True)["prs"]
assert kept == good, "a limit replaced the last good list"
print("ok d: a limit serves the last good list")


# (e) a background refresh that meets a limit ends quietly and frees its key
def blocked():
    raise github.Limited("core", time.time() + 60)


board.gh_busy.add("probe-key")
board.gh_refresh("probe-key", blocked)
assert "probe-key" not in board.gh_busy
print("ok e: background refresh survives a limit")
timeout_calls = []
old_run, old_save = board.github.run, board.gh_save
old_tuning = dict(board.config.CFG.tuning)
try:
    board.config.CFG.tuning["gh_api_timeout_seconds"] = 7
    board.github.run = lambda args, **kwargs: timeout_calls.append(kwargs) or subprocess.CompletedProcess(args, 0, "null", "")
    board.gh_save = lambda: None
    board.gh_fetch("tuning-timeout", ["api", "user"])
    assert timeout_calls[0]["timeout"] == 7, f"expected gh_api_timeout_seconds=7, got {timeout_calls[0]}"
finally:
    board.github.run, board.gh_save = old_run, old_save
    board.config.CFG.tuning.clear()
    board.config.CFG.tuning.update(old_tuning)
print("ok f: non-list API reads use gh_api_timeout_seconds")

detail = {"number": 7, "title": "x", "url": "u", "state": "OPEN", "isDraft": False, "author": {},
          "headRefName": "branch", "baseRefName": "main", "headRefOid": SHA, "createdAt": "", "updatedAt": "",
          "mergedAt": None, "closedAt": None, "mergeable": "", "mergeStateStatus": "", "reviewDecision": "",
          "labels": [], "closingIssuesReferences": [], "comments": [], "reviews": [], "files": [], "commits": [],
          "statusCheckRollup": None, "body": "", "additions": 0, "deletions": 0, "changedFiles": 0}
old_detail = {name: getattr(board, name) for name in
              ("gh_json", "ledger_rows", "tok_maps", "usd_maps", "checks", "chain_state", "retry_capped", "capped",
               "lock_info", "control_view", "screens_of", "dependencies", "gh_cache")}
old_run = board.subprocess.run
old_tuning = dict(board.config.CFG.tuning)
git_timeouts = []

def detail_json(key, *_args, **_kwargs):
    return detail if key == "pr:7" else []

def record_git_run(args, **kwargs):
    git_timeouts.append(kwargs.get("timeout"))
    return subprocess.CompletedProcess(args, 0)

def empty_list(*_args):
    return []

def empty_maps():
    return ({}, {})

def empty_dict(*_args):
    return {}

def false_value(*_args):
    return False

def no_value(*_args):
    return None

try:
    board.config.CFG.tuning.update(gh_api_timeout_seconds=7, git_timeout_seconds=60)
    board.gh_json = detail_json
    board.ledger_rows = empty_list
    board.tok_maps = empty_maps
    board.usd_maps = empty_maps
    board.checks = empty_list
    board.chain_state = empty_dict
    board.retry_capped = false_value
    board.capped = false_value
    board.lock_info = no_value
    board.control_view = no_value
    board.screens_of = no_value
    board.dependencies = None
    board.gh_cache = {"pr:7": (time.time(), {})}
    board.subprocess.run = record_git_run
    board.pr_detail(7)
    assert git_timeouts == [60], f"local git show must use git_timeout_seconds=60, got {git_timeouts}"
finally:
    for name, value in old_detail.items():
        setattr(board, name, value)
    board.subprocess.run = old_run
    board.config.CFG.tuning.clear()
    board.config.CFG.tuning.update(old_tuning)
print("ok g: PR detail's git read uses git_timeout_seconds")
print("all 353 board limit checks passed")
