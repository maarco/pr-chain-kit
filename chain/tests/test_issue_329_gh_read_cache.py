"""#329: pick's GitHub reads are shared through a short file cache, and a head commit's date is read once per SHA.

The loop runs `pick` every 10 seconds while chains are out. Before this, every pick read all open PRs with their files,
500 issues and one commit per open PR again, and `auto` (pick_issue) read its own PR and issue lists: 1,221 gh calls in
15 minutes on one host. A second module load stands for a second pr-chain process of the same repo."""
import importlib.machinery
import importlib.util
import os
import pathlib
import tempfile
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
os.environ["KIT_WORK"] = tempfile.mkdtemp(prefix="ghcache329--prc")
calls = []


def fake_gh(*args, **_kwargs):
    calls.append(args)
    if args[:2] == ("pr", "list"):
        return [{"number": 7, "title": "t", "body": "Fixes #3", "headRefName": "fix/x", "headRefOid": "abc123",
                 "closingIssuesReferences": [], "labels": [], "files": [], "additions": 1, "deletions": 1,
                 "isDraft": False, "mergeStateStatus": "CLEAN", "author": {"login": "owner"}, "baseRefName": "main"}]
    if args[:2] == ("issue", "list"):
        return [{"number": 3, "title": "i", "labels": [{"name": "priority/p1"}], "assignees": []}]
    if args[0] == "api" and "/commits/" in args[1]:
        return {"commit": {"committer": {"date": "2026-01-01T00:00:00Z"}}}
    raise AssertionError(f"unexpected gh call {args}")


def load():
    """A fresh copy of bin/pr-chain, as a second pr-chain process of the same repo would load it."""
    loader = importlib.machinery.SourceFileLoader("prchain329", str(ROOT / "bin/pr-chain"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain329", loader))
    loader.exec_module(mod)
    __import__("gh_legacy").legacy(mod)  # its gh_json stubs answer the GitHub client too (#353)
    mod.gh_json = fake_gh
    mod.chain_pushed = lambda _head: False
    return mod


def count(kind):
    return sum(1 for a in calls if a[:2] == kind or (kind == "commit" and a[0] == "api" and "/commits/" in a[1]))


one = load()
one.list_prs()
one.list_prs()
one.issue_prios()
one.issue_prios()
pr = {"number": 7, "headRefOid": "abc123", "author": {"login": "owner"}}
one.owner_reason(pr, "")
one.owner_reason(pr, "")
assert count(("pr", "list")) == 1, f"open PRs read {count(('pr', 'list'))} times inside the window"
assert count(("issue", "list")) == 1, f"open issues read {count(('issue', 'list'))} times inside the window"
assert count("commit") == 1, f"one head commit read {count('commit')} times"

two = load()  # another process of the same repo reads the same answers, not GitHub
two.list_prs()
two.issue_prios()
two.owner_reason(pr, "")
assert count(("pr", "list")) == 1 and count(("issue", "list")) == 1 and count("commit") == 1, calls

# pick_issue (auto) reuses the shared lists instead of making its own calls.
two.sh = lambda *_a, **_k: type("P", (), {"stdout": "", "returncode": 0})()
two.build_history = dict
two.issue_owner_reason = lambda *_a, **_k: None
two.pick_issue()
assert count(("pr", "list")) == 1 and count(("issue", "list")) == 1, f"pick_issue made its own list calls: {calls}"

# Past the window the lists are read again; a commit's date never is (it cannot change).
old = time.time() - 3600
for f in pathlib.Path(os.environ["KIT_WORK"]).rglob("*.json"):
    os.utime(f, (old, old))
two.list_prs()
two.issue_prios()
two.owner_reason(pr, "")
assert count(("pr", "list")) == 2, calls
assert count(("issue", "list")) == 2, calls
assert count("commit") == 1, calls

# Two processes arriving together at an empty cache should serialize the miss and share one GitHub read.
cache_file = one.GH_CACHE / "open-prs.json"
cache_file.unlink()
before = count(("pr", "list"))
start = threading.Barrier(3)

def slow_gh(*args):
    calls.append(args)
    time.sleep(0.1)
    return []

one.gh_json = two.gh_json = slow_gh
threads = [threading.Thread(target=lambda module=module: (start.wait(), module.list_prs())) for module in (one, two)]
for thread in threads:
    thread.start()
start.wait()
for thread in threads:
    thread.join()
assert count(("pr", "list")) - before == 1, "simultaneous cold picks duplicated the open-PR read"
print("PASS")
