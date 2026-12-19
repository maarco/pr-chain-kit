"""pr_info reads an open PR's closing issues and review decision from the one open-PR GraphQL query (#499).

Every idle selection asked GitHub once per parked PR (`gh pr view --json closingIssuesReferences,reviewDecision`),
right after the same selection had read those fields for every open PR in one query. Four loops did this about
twice a minute, which spent the account's GraphQL budget. pr_info must use the open-PR query (shared through the
cache) and only ask per PR for a PR that query does not cover."""
import fixture_config  # noqa: I001
import atexit, importlib.machinery, importlib.util, os, pathlib, shutil, sys, tempfile

sys.dont_write_bytecode = True
root = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "chain"))
tmp = pathlib.Path(tempfile.mkdtemp(prefix="pr-info-links--prc")).resolve()
atexit.register(shutil.rmtree, tmp, True)

env_os = {k: v for k, v in os.environ.items() if not k.startswith(("KIT_", "PR_CHAIN_", "GH_", "GITHUB_"))}
os.environ.clear()
os.environ.update(env_os)
os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(tmp / "work"), PR_CHAIN_WT_ROOT=str(tmp / "wt"))
loader = importlib.machinery.SourceFileLoader("prchain", str(root / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader))
loader.exec_module(pc)

LINKS = {7: {"closingIssuesReferences": [{"number": 3, "repository": pc.REPO}], "reviewDecision": "APPROVED",
             "mergeStateStatus": "CLEAN"}}


class Client:
    def __init__(self):
        self.link_ages = []

    def pr(self, n, max_age=15):
        return {"number": n, "state": "OPEN" if n == 7 or n == 8 else "MERGED", "headRefOid": "a" * 40}

    def files(self, n, sha):
        return []

    def pr_links(self, max_age=600, *, allow_stale=True):
        self.link_ages.append((max_age, allow_stale))
        if self.blocked:
            raise pc.github.Limited("graphql", 1797600000)
        return LINKS

    blocked = False


client = Client()
views = []
pc.gh_client = lambda: client
pc.gh_json = lambda *a: views.append(a) or {"closingIssuesReferences": [{"number": 9}], "reviewDecision": None}

info = pc.pr_info(7, fresh=True)
assert views == [], f"an open PR in the open-PR query must not cost a per-PR GraphQL read: {views}"
assert info["closingIssuesReferences"] == LINKS[7]["closingIssuesReferences"], info
assert info["reviewDecision"] == "APPROVED", info
pc.pr_info(7)
assert views == [], views
# Approval checks (BATCH-READY, batch landing) call pr_info without fresh=True and decide on reviewDecision, so
# every read takes the query at most 15 s old and never a stale copy kept while GraphQL is blocked.
assert client.link_ages == [(15, False), (15, False)], f"links at most 15 s old, never stale: {client.link_ages}"
client.blocked = True
try:
    pc.pr_info(7)
    raise AssertionError("a blocked GraphQL query must stop the read, not fall back to a stale review decision")
except pc.github.Limited:
    pass
client.blocked = False

# An open PR newer than the query, and a closed PR, still ask GitHub for that PR.
info = pc.pr_info(8)
assert len(views) == 1 and views[0][:3] == ("pr", "view", "8"), views
assert info["closingIssuesReferences"] == [{"number": 9}], info
pc.pr_info(5, fresh=True)
assert len(views) == 2 and views[1][:3] == ("pr", "view", "5"), views

print("test_issue_499_pr_info_links: ok")
