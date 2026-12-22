"""For tests written before #353, which stub `gh_json` with `gh pr list/view --json` answers: legacy(module) points
the loaded bin/pr-chain's GitHub client at that stub, so those tests keep exercising the chain logic they were written
for and never reach GitHub. New tests stub gh itself with github.set_spawn (test_issue_353_github_client.py)."""

LIST_FIELDS = ("number,title,isDraft,headRefName,headRefOid,mergeStateStatus,author,isCrossRepository,additions,deletions,"
               "files,body,labels,closingIssuesReferences,baseRefName")
VIEW_FIELDS = ("number,state,title,body,isDraft,headRefName,headRefOid,mergeStateStatus,author,isCrossRepository,"
               "closingIssuesReferences,files,baseRefName,reviewDecision,labels,updatedAt")


class LegacyClient:
    """github.Client's read methods, answered by the module's (stubbed) gh_json, looked up at call time."""

    dry = False

    def __init__(self, mod):
        self.mod, self.last = mod, None

    def _gh(self, *args):
        return self.mod.gh_json(*args)

    def prs(self, state="open", **_kw):
        return self._gh("pr", "list", "-R", self.mod.REPO, "--state", state, "--limit", "100", "--json", LIST_FIELDS)

    def issues(self, state="open", **_kw):
        return self._gh("issue", "list", "-R", self.mod.REPO, "--state", state, "--limit", "500", "--json",
                        "number,title,labels,assignees")

    def pr(self, n, **_kw):
        self.last = n
        return self._gh("pr", "view", str(n), "-R", self.mod.REPO, "--json", VIEW_FIELDS)

    def files(self, n, _sha):
        return (self.pr(n) or {}).get("files") or []

    def checks(self, _sha, **_kw):
        return self._gh("pr", "view", str(self.last), "-R", self.mod.REPO, "--json",
                        "headRefOid,statusCheckRollup")["statusCheckRollup"]

    def pr_links(self, **_kw):
        return {}


def legacy(mod):
    mod._CLIENT[:] = [LegacyClient(mod)]
    return mod


def offline():
    """Answer every gh process (any loaded module, the guard's identity lookups included) the way a gh with no network
    would: exit 1. Call it after loading bin/pr-chain or the board, which set their own spawn at import."""
    import subprocess

    import github
    github.set_spawn(lambda argv, env=None, cwd=None, timeout=300, input=None:
                     subprocess.CompletedProcess(argv, 1, "", "gh is stubbed in tests"))
