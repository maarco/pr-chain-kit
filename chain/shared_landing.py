"""Run the landing helper's GitHub writes under the controller's current PR claims."""
import hashlib
import json
import re
import subprocess

import github
from shared_authority import (
    ClaimLifecycle,
    ResourceIdentity,
    ResourceKind,
    SharedAuthority,
)
from shared_batch import BatchPublisher
from shared_publisher import Confirmed, PendingEffect, Publisher, Unknown

CONTEXT = "PR_CHAIN_LANDING_OWNERS"


def worker_context(owner, batch, repo, pr, head):
    if batch is None:
        if owner is None or owner.resource != ResourceIdentity(repo, ResourceKind.PR, pr):
            raise ValueError("landing requires ownership of this PR")
        snapshots = [owner.snapshot]
    else:
        snapshots = batch.authority.members
    rows = [{"number": m.record.resource.number, "generation": m.record.generation, "run_id": m.record.run_id}
            for m in snapshots]
    return json.dumps({"repo": repo, "pr": pr, "head": head, "claims": rows, "batch": batch is not None})


def publisher_from_context(config, text, repo, pr, head):
    ctx = json.loads(text)
    if (ctx["repo"], ctx["pr"], ctx["head"]) != (repo, pr, head):
        raise ValueError("landing helper received ownership for another PR or head")
    auth = SharedAuthority.from_config(config.SHARED_CONFIG, config.CFG.checkout)
    members = []
    for row in ctx["claims"]:
        identity = ResourceIdentity(repo, ResourceKind.PR, row["number"])
        snap = auth.read(identity)
        if (snap is None or snap.record.generation != row["generation"] or snap.record.run_id != row["run_id"]
                or snap.record.lifecycle not in (ClaimLifecycle.WORKING, ClaimLifecycle.CLAIMED)):
            raise PendingEffect("landing ownership changed before dispatch")
        members.append(snap)
    if ctx["batch"]:
        return BatchPublisher(auth, members, branch_prefix=config.CFG.batch_branch_prefix)
    if len(members) != 1 or members[0].record.resource.number != pr:
        raise ValueError("landing helper needs the claim for its PR")
    return Publisher(auth, members[0])


def observe(details, *, env=None):
    repo, number, head = details["repository"], details["pr"], details["head"]
    prefix = f"repos/{repo}"
    kind = details["action"]
    def read(path, pages=False):
        flags = ["--paginate", "--slurp"] if pages else []
        response = json.loads(github.run(["api", path, *flags], env=env, check=True).stdout)
        return [row for page in response for row in page] if pages else response
    if kind == "status":
        rows = read(f"{prefix}/commits/{head}/statuses", True)
        done = any(r["context"] == "review/independent" and r["state"] == "success"
                   and r["creator"]["login"] == details["actor"] for r in rows)
    elif kind == "approve":
        rows = read(f"{prefix}/pulls/{number}/reviews", True)
        done = any(r["state"] == "APPROVED" and r["commit_id"] == head and r["user"]["login"] == details["actor"]
                   for r in rows)
    else:
        pr = read(f"{prefix}/pulls/{number}")
        observed_head = (pr.get("head") or {}).get("sha")
        if kind == "merge" and pr.get("state") == "open" and observed_head and observed_head != head:
            return Confirmed({"returncode": 1, "stdout": "", "stderr": "the pinned merge head changed"})
        done = ((pr.get("base") or {}).get("ref") == details["base"] and pr["head"]["sha"] == head
                and (pr.get("merged") is True if kind == "merge" else pr.get("draft") is False))
    return Confirmed({"returncode": 0, "stdout": "", "stderr": ""}) if done else Unknown


def run(publisher, repo, pr, head, actor, args, env, *, base):
    """Fence the four mutations of the trusted exact-head land helper. Reads use its normal client."""
    args = list(args)
    if args[:2] == ["api", "-X"] and args[2] == "POST":
        allowed = {f"repos/{repo}/statuses/{head}": "status", f"repos/{repo}/pulls/{pr}/reviews": "approve"}
        action = allowed[args[3]]
        if action == "approve" and f"commit_id={head}" not in args:
            raise ValueError("approval requires the reviewed head")
    elif args[:2] == ["pr", "ready"] and args[2:] == [str(pr), "-R", repo]:
        action = "ready"
    elif args[:2] == ["pr", "merge"] and args[2:] == [str(pr), "-R", repo, "--merge", "--match-head-commit", head]:
        action = "merge"
    else:
        raise ValueError("unknown landing write")
    details = {"action": action, "repository": repo, "pr": pr, "head": head, "actor": actor, "base": base}
    op = "land:" + hashlib.sha256(json.dumps(details, sort_keys=True).encode()).hexdigest()
    github.guard_for(env).check(github.resource_of(args))
    def send():
        result = github.run(args, env=env)
        if result.returncode == 0:
            if action == "merge" and not isinstance(observe(details, env=env), Confirmed):
                raise PendingEffect("GitHub has accepted the merge request without confirming the reviewed head and base")
            return {"returncode": 0, "stdout": "", "stderr": ""}
        # These HTTP responses establish rejection. A disconnect or server error
        # needs a provider read before retrying or transferring ownership.
        text = (result.stderr or "") + "\n" + (result.stdout or "")
        denial = re.search(r"\bHTTP (401|403|404|422)\b", text)
        merge_refusal = (re.search(r"\bnot mergeable:\s+the head branch is not up to date with the base branch\b", text,
                                   re.IGNORECASE) if action == "merge" else None)
        refusal = denial or merge_refusal
        if refusal:
            return {"returncode": result.returncode, "stdout": "", "stderr": refusal.group(0)}
        status = re.search(r"\bHTTP \d{3}\b", text)
        raise PendingEffect(f"GitHub landing request is unconfirmed (exit {result.returncode}, "
                            f"{status.group(0) if status else 'no HTTP status'})")
    result = publisher.perform(op, "github-land", details, send, lambda d: observe(d, env=env))
    proc = subprocess.CompletedProcess(args, result["returncode"], result["stdout"], result["stderr"])
    if proc.returncode:
        raise github.GitHubError(proc.stderr)
    return proc
