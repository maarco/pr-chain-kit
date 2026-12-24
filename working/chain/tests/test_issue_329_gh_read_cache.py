"""#329: pick's GitHub reads are shared by every pr-chain process of a repo, and a head commit's date is read once per SHA.

The loop runs `pick` every 10 seconds while chains are out. Before #329 every pick read all open PRs with their files,
500 issues and one commit per open PR again: 1,221 gh calls in 15 minutes on one host. Since #353 the lists come through
chain/github.py: inside the window no request at all, after it a conditional request that costs no rate limit when
nothing changed. A second module load stands for a second pr-chain process of the same repo."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import importlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tempfile.mkdtemp(prefix="ghcache329--prc"),
                  PR_CHAIN_STATE_DIR=tempfile.mkdtemp(prefix="ghcache329-state-"), GH_TOKEN="ghp_" + "E" * 36)
sys.path.insert(0, str(ROOT / "chain"))
github = importlib.import_module("github")

calls = []  # gh_json calls (commit dates) and gh starts (lists), as argument tuples
SLOW = [0]


def fake_gh(*args, **_kwargs):
    calls.append(args)
    if args[0] == "api" and "/commits/" in args[1]:
        return {"commit": {"committer": {"date": "2026-01-01T00:00:00Z"}}}
    raise AssertionError(f"unexpected gh_json call {args}")


def spawn(argv, env=None, cwd=None, timeout=300, input=None):
    a = tuple(str(x) for x in argv[1:])
    def ok(out):
        return subprocess.CompletedProcess(argv, 0, out, "")
    if a[:2] == ("api", "user"):
        return ok("owner\n")
    if a[:2] == ("api", "graphql"):
        return ok(json.dumps({"data": {"repository": {"pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": []}}}}))
    calls.append(a)
    time.sleep(SLOW[0])
    path, etag = a[-1], '"v1"'
    if "If-None-Match: " + etag in a:
        return subprocess.CompletedProcess(argv, 1, f"HTTP/2.0 304 Not Modified\r\netag: {etag}\r\n\r\n", "")
    if "/pulls?" in path:
        body = [{"number": 7, "title": "t", "body": "Fixes #3", "state": "open", "user": {"login": "owner"}, "labels": [],
                 "head": {"ref": "fix/x", "sha": "abc123", "repo": {"full_name": "example-org/example-repo"}},
                 "base": {"ref": "main", "repo": {"full_name": "example-org/example-repo"}}}]
    elif "/issues?" in path:
        body = [{"number": 3, "title": "i", "state": "open", "labels": [{"name": "priority/p1"}], "assignees": []}]
    elif "/files" in path:
        body = []
    else:
        raise AssertionError(f"unexpected gh start {a}")
    return ok(f"HTTP/2.0 200 OK\r\netag: {etag}\r\n\r\n" + json.dumps(body))


def load():
    """A fresh copy of bin/pr-chain, as a second pr-chain process of the same repo would load it."""
    loader = importlib.machinery.SourceFileLoader("prchain329", str(ROOT / "bin/pr-chain"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain329", loader))
    loader.exec_module(mod)
    github.set_spawn(spawn)
    mod.gh_json = fake_gh
    mod.chain_pushed = lambda _head: False
    return mod


def count(kind):
    if kind == "commit":
        return sum(1 for a in calls if a[0] == "api" and len(a) > 1 and "/commits/" in a[1])
    return sum(1 for a in calls if a[-1].split("/")[-1].startswith(kind + "?"))


def conditional(kind):
    return sum(1 for a in calls if a[-1].split("/")[-1].startswith(kind + "?") and any("If-None-Match" in x for x in a))


one = load()
one.list_prs()
one.list_prs()
one.issue_prios()
one.issue_prios()
pr = {"number": 7, "headRefOid": "abc123", "author": {"login": "owner"}}
one.owner_reason(pr, "")
one.owner_reason(pr, "")
assert count("pulls") == 1, f"open PRs read {count('pulls')} times inside the window"
assert count("issues") == 1, f"open issues read {count('issues')} times inside the window"
assert count("commit") == 1, f"one head commit read {count('commit')} times"

two = load()  # another process of the same repo reads the same answers, not GitHub
two.list_prs()
two.issue_prios()
two.owner_reason(pr, "")
assert count("pulls") == 1 and count("issues") == 1 and count("commit") == 1, calls

# pick_issue (auto) reuses the shared lists instead of making its own calls.
two.sh = lambda *_a, **_k: type("P", (), {"stdout": "", "returncode": 0})()
two.build_history = dict
two.issue_owner_reason = lambda *_a, **_k: None
two.pick_issue()
assert count("pulls") == 1 and count("issues") == 1, f"pick_issue made its own list calls: {calls}"

# Past the window the lists are asked again, conditionally (a 304 costs no rate limit); a commit's date never is.
for f in pathlib.Path(os.environ["KIT_WORK"]).rglob("gh-cache/*/*.json"):
    entry = json.loads(f.read_text())
    entry["fetched"] = time.time() - 3600
    f.write_text(json.dumps(entry))
two.list_prs()
two.issue_prios()
two.owner_reason(pr, "")
assert count("pulls") == 2 and conditional("pulls") == 1, calls
assert count("issues") == 2 and conditional("issues") == 1, calls
assert count("commit") == 1, calls

# Two processes arriving together at an empty cache serialize the miss and share one GitHub read.
for f in pathlib.Path(os.environ["KIT_WORK"]).rglob("gh-cache/*/repos_example-org*pulls*"):
    f.unlink()
before, SLOW[0] = count("pulls"), 0.1
start = threading.Barrier(3)
threads = [threading.Thread(target=lambda module=module: (start.wait(), module.list_prs())) for module in (one, two)]
for thread in threads:
    thread.start()
start.wait()
for thread in threads:
    thread.join()
assert count("pulls") - before == 1, "simultaneous cold picks duplicated the open-PR read"
print("PASS")
