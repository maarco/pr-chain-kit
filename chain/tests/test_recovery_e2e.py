"""Recovery proof for pr-chain: the real bin/pr-chain runs as child processes and recovers from its common stops.

Each stop is reached by one real run, and a later real run carries the PR on: RECOVERY-RETRY (the shared claim is
refused once), WAITING-CI (checks pending), ERROR (a non-JSON gh answer) and RESTING (a failed review, then the rest
clears). RealProgramKill SIGKILLs a Docker container in the middle of a review; the next container picks the same PR up
at the same review round and lands it. That class needs RECOVERY_DOCKER=1 and a Docker daemon; without them it is
skipped with that reason, and the other classes run in CI.

Stand-ins, all in one private folder per scenario: a fake gh first on PATH answers from gh-state.json and logs every
call, notify-stub logs and exits, git-ssh-local serves the local bare origin, and the review and fix roles are fake
commands that write their own verdict or commit from a script file and call no model. Every run gets its own HOME,
KIT_WORK, worktree root, guard folder and models file. Its PATH holds only the stand-ins and the interpreter's folder,
so no mise or asdf shim reads the real HOME. Nothing reads ~/.kollab, ~/pr-chain or the real gh configuration.

Run: python -B chain/tests/test_recovery_e2e.py
     RECOVERY_DOCKER=1 python -B chain/tests/test_recovery_e2e.py RealProgramKill
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import fixture_config  # noqa: E402

PR = 101
REPO = "example-org/example-repo"
BRANCH = "fixture/101"
CHECKS = ("ci/tests", "ci/standards-check", "ci/security-scan")
CHAIN_ARGS = [
    "run", str(PR), "--land", "--no-gate", "--no-post", "--no-human",
    "--review-model", "cmd:review", "--fix-model", "cmd:fix", "--escalate-model", "cmd:escalate",
]
RESUME_ARGS = ["resume", *CHAIN_ARGS[2:]]  # the loop continues a WAITING-CI pull request with `resume`, not `run`
# The shared-mode guard reads origin's host and owner/repo from its URL, so origin keeps a GitHub-looking scp-style URL.
# GIT_SSH_COMMAND points git at git-ssh-local, which serves the local bare repo; no host is contacted.
GITHUB_URL = f"github.com:{REPO}.git"
IMAGE = "pr-chain-recovery-proof:py314-git"
CONTAINER_PATH = "/usr/local/bin:/usr/bin:/bin"
TIMEOUT = 600  # one run takes seconds on an idle machine and minutes on a busy one
POLL = 0.2

GH_STUB = r'''#!/usr/bin/env python3
"""Stand-in gh: answers from RECOVERY_GH_STATE, logs every call, never reaches GitHub."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

STATE = Path(os.environ["RECOVERY_GH_STATE"])
LOG = Path(os.environ["RECOVERY_GH_LOG"])


def save(data):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(STATE)


def head_of(data, branch):
    return subprocess.run(["git", "-C", data["origin"], "rev-parse", f"refs/heads/{branch}"],
                          capture_output=True, text=True, check=True).stdout.strip()


def merge(data, number):
    """Merge for real: a two-parent commit on origin's main, which the chain fetches and checks. The branches never conflict."""
    pr, head = data["prs"][str(number)], head_of(data, data["prs"][str(number)]["headRefName"])
    git = ["git", "-C", data["origin"], "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid"]
    commit = subprocess.run([*git, "commit-tree", f"{head}^{{tree}}", "-p", "refs/heads/main", "-p", head, "-m", f"merge #{number}"],
                            capture_output=True, text=True, check=True).stdout.strip()
    subprocess.run([*git, "update-ref", "refs/heads/main", commit], check=True)
    pr.update(state="MERGED", mergeCommit={"oid": commit}, mergedBy={"login": data["login"]})
    data.setdefault("merges", []).append(int(number))


def view(data, number):
    pr = data["prs"][str(number)]
    green = lambda state: state == "SUCCESS"
    rollup = [{"__typename": "CheckRun", "name": name, "status": "COMPLETED" if green(state) else "IN_PROGRESS",
               "conclusion": "SUCCESS" if green(state) else ""} for name, state in pr["checks"].items()]
    return {"number": int(number), "title": pr["title"], "body": "", "state": pr["state"], "isDraft": False,
            "headRefName": pr["headRefName"], "headRefOid": head_of(data, pr["headRefName"]), "baseRefName": "main",
            "mergeStateStatus": "CLEAN", "mergeable": "MERGEABLE", "author": {"login": pr["author"]},
            "isCrossRepository": False, "additions": 1, "deletions": 0,
            "files": [{"path": "feature.txt", "additions": 1, "deletions": 0}],
            "labels": [{"name": name} for name in pr["labels"]], "closingIssuesReferences": [],
            "baseRefOid": head_of(data, "main"), "mergeCommit": pr.get("mergeCommit"), "mergedBy": pr.get("mergedBy"),
            "reviewDecision": "", "updatedAt": pr.get("updatedAt", "2026-12-21T00:00:00Z"), "statusCheckRollup": rollup}


def rest_pull(data, number):
    """The REST pull object for `gh api -i repos/OWNER/REPO/pulls/N`, built from the same state as `pr view`."""
    pr = view(data, number)
    return {"number": pr["number"], "title": pr["title"], "body": "", "state": "open" if pr["state"] == "OPEN" else "closed", "draft": False,
            "merged": pr["state"] == "MERGED", "merged_at": None, "mergeable": True, "mergeable_state": "clean",
            "labels": pr["labels"], "user": {"login": pr["author"]["login"]},
            "head": {"sha": pr["headRefOid"], "ref": pr["headRefName"],
                     "repo": {"full_name": data["repo"], "fork": False}},
            "base": {"ref": "main", "sha": head_of(data, "main"), "repo": {"full_name": data["repo"]}},
            "html_url": f"https://github.com/{data['repo']}/pull/{number}", "updated_at": pr["updatedAt"],
            "created_at": pr["updatedAt"], "closed_at": None, "requested_reviewers": [], "requested_teams": [],
            "author_association": "OWNER", "maintainer_can_modify": False, "auto_merge": None}


def answer_api(data, args):
    """`gh api [-i] ENDPOINT`: the include block the chain parses (status line, headers, blank line, JSON)."""
    path = next((a for a in args if a.startswith("repos/") or a == "user"), "")
    m = re.fullmatch(r"repos/([^/]+/[^/]+)/pulls/(\d+)", path)
    if m and int(m.group(2)) in {int(n) for n in data["prs"]}:
        body = json.dumps(rest_pull(data, int(m.group(2))))
        return f'HTTP/2.0 200 OK\ncontent-type: application/json\n\n{body}'
    if path == "user":
        return "HTTP/2.0 200 OK\ncontent-type: application/json\n\n" + json.dumps({"login": data["login"]})
    if re.fullmatch(r"repos/[^/]+/[^/]+/labels/.+", path):  # the claim label: a repository label that exists
        name = path.rsplit("/", 1)[1].replace("%2F", "/")
        return "HTTP/2.0 200 OK\ncontent-type: application/json\n\n" + json.dumps({"name": name, "color": "ededed", "description": ""})
    m = re.fullmatch(r"repos/([^/]+/[^/]+)/issues/(\d+)/comments(\?.*)?", path)
    if m and int(m.group(2)) in {int(n) for n in data["prs"]}:
        found = data.get("issue_comments", {}).get(m.group(2), [])
        return "HTTP/2.0 200 OK\ncontent-type: application/json\n\n" + json.dumps(found)
    m = re.fullmatch(r"repos/([^/]+/[^/]+)/issues/(\d+)/labels(\?.*)?", path)
    if m and int(m.group(2)) in {int(n) for n in data["prs"]}:
        labels = [{"name": name} for name in data["prs"][m.group(2)]["labels"]]
        return "HTTP/2.0 200 OK\ncontent-type: application/json\n\n" + json.dumps(labels)
    m = re.fullmatch(r"repos/([^/]+/[^/]+)/issues/(\d+)", path)
    if m and int(m.group(2)) in {int(n) for n in data["prs"]}:
        pr = view(data, int(m.group(2)))
        issue = {"number": pr["number"], "title": pr["title"], "body": "", "state": pr["state"].lower(),
                 "labels": pr["labels"], "user": {"login": pr["author"]["login"]},
                 "pull_request": {"url": f"https://api.github.com/repos/{data['repo']}/pulls/{pr['number']}"},
                 "html_url": f"https://github.com/{data['repo']}/pull/{pr['number']}", "comments": 0,
                 "assignees": [], "milestone": None, "updated_at": pr["updatedAt"], "created_at": pr["updatedAt"],
                 "closed_at": None}
        return "HTTP/2.0 200 OK\ncontent-type: application/json\n\n" + json.dumps(issue)
    if re.fullmatch(r"repos/[^/]+/[^/]+/pulls(\?.*)?", path):  # the open-PR list the capacity check reads
        rows = [rest_pull(data, int(n)) for n, pr in data["prs"].items() if pr["state"] == "OPEN"]
        return "HTTP/2.0 200 OK\ncontent-type: application/json\n\n" + json.dumps(rows)
    ok = "HTTP/2.0 200 OK\ncontent-type: application/json\n\n"
    m = re.fullmatch(r"repos/[^/]+/[^/]+/commits/([0-9a-f]{40})/(check-runs|status|statuses)(\?.*)?", path)
    if m:
        statuses = [row for row in data.get("statuses", []) if row["sha"] == m.group(1)]
        if m.group(2) == "statuses":
            return ok + json.dumps(statuses)
        if m.group(2) == "status":
            return ok + json.dumps({"total_count": len(statuses), "statuses": statuses})
        runs = [{"id": i, "name": name, "status": "completed" if state != "PENDING" else "in_progress",
                 "conclusion": state.lower() if state != "PENDING" else None, "started_at": "2026-12-21T00:00:00Z",
                 "created_at": "2026-12-21T00:00:00Z", "html_url": f"https://github.com/{data['repo']}/runs/{i}"}
                for i, (name, state) in enumerate(next(iter(data["prs"].values()))["checks"].items(), 1)]
        return ok + json.dumps({"total_count": len(runs), "check_runs": runs})
    if re.fullmatch(r"repos/[^/]+/[^/]+/rules/branches/main", path):
        checks = [{"context": name} for name in next(iter(data["prs"].values()))["checks"]]
        return ok + json.dumps([{"type": "required_status_checks", "parameters": {"required_status_checks": checks}}])
    m = re.fullmatch(r"repos/[^/]+/[^/]+/pulls/(\d+)/reviews(\?.*)?", path)
    if m:
        return ok + json.dumps(data.get("reviews", {}).get(m.group(1), []))
    m = re.fullmatch(r"repos/[^/]+/[^/]+/issues/(\d+)/(events|timeline)(\?.*)?", path)
    if m:
        return ok + json.dumps(data.get("issue_events", {}).get(m.group(1), []))
    if re.fullmatch(r"repos/[^/]+/[^/]+/pulls/\d+/(files|comments)(\?.*)?", path):
        return "HTTP/2.0 200 OK\ncontent-type: application/json\n\n[]"
    return None


def main(argv):
    with LOG.open("a", encoding="utf-8") as log:
        log.write(json.dumps(argv) + "\n")
    data = json.loads(STATE.read_text(encoding="utf-8"))
    if argv[:2] == ["auth", "token"]:
        print("not-a-token")
        return 0
    if argv[:2] == ["api", "user"]:
        print(data["login"] if "--jq" in argv else json.dumps({"login": data["login"]}))
        return 0
    if argv[:2] == ["api", "graphql"]:
        query = next((a[len("query="):] for a in argv if a.startswith("query=")), "")
        if "pullRequests(" not in query:
            print("stand-in gh has no answer for this GraphQL query", file=sys.stderr)
            return 2
        nodes = [{"number": int(n), "reviewDecision": "", "mergeStateStatus": "CLEAN",
                  "closingIssuesReferences": {"nodes": []}}
                 for n, pr in data["prs"].items() if pr["state"] == "OPEN"]
        print(json.dumps({"data": {"repository": {"pullRequests": {
            "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}}}))
        return 0
    if argv[:1] == ["api"] and re.fullmatch(r"repos/[^/]+/[^/]+/git/ref/heads/.+", next((a for a in argv if a.startswith("repos/")), "")):
        branch = next(a for a in argv if a.startswith("repos/")).split("/git/ref/heads/", 1)[1]
        if data.get("connection_lost") and data.get("issue_comments"):  # only once the run has claimed the PR
            print('Get "https://api.github.com/": dial tcp: lookup api.github.com: no such host', file=sys.stderr)
            return 1
        sha = head_of(data, branch)
        print(sha if "--jq" in argv else json.dumps({"ref": f"refs/heads/{branch}", "object": {"sha": sha, "type": "commit"}}))
        return 0
    if argv[:1] == ["api"] and "POST" in argv and any(a.endswith("/labels") for a in argv):
        path = next(a for a in argv if a.startswith("repos/"))
        number = re.search(r"/issues/(\d+)/labels$", path).group(1)
        body = json.loads(sys.stdin.read() or "{}")
        names = body if isinstance(body, list) else body.get("labels", [])
        labels = data["prs"][number]["labels"]
        labels.extend(name for name in names if name not in labels)
        save(data)
        print(json.dumps([{"name": name} for name in labels]))
        return 0
    if argv[:1] == ["api"] and "POST" in argv and any(a.endswith("/comments") for a in argv):
        path = next(a for a in argv if a.startswith("repos/"))
        number = re.search(r"/issues/(\d+)/comments$", path).group(1)
        body = json.loads(sys.stdin.read() or "{}")
        comments = data.setdefault("issue_comments", {}).setdefault(number, [])
        comment = {"id": 1000 + len(comments), "body": body.get("body", ""), "user": {"login": data["login"]},
                   "created_at": "2026-12-21T00:00:00Z", "updated_at": "2026-12-21T00:00:00Z",
                   "html_url": f"https://github.com/{data['repo']}/pull/{number}#issuecomment"}
        comments.append(comment)
        save(data)
        print(json.dumps(comment))
        return 0
    if argv[:1] == ["api"] and "PATCH" in argv:
        path = next(a for a in argv if a.startswith("repos/"))
        match = re.search(r"/issues/comments/(\d+)$", path)
        if match:
            comment_id = int(match.group(1))
            body = json.loads(sys.stdin.read() or "{}")
            for comments in data.get("issue_comments", {}).values():
                for comment in comments:
                    if comment["id"] == comment_id:
                        comment["body"] = body.get("body", "")
                        save(data)
                        print(json.dumps(comment))
                        return 0
    target = next((a for a in argv if a.startswith("repos/")), "")
    if argv[:1] == ["api"] and "POST" in argv and re.search(r"/(statuses/[0-9a-f]{40}|pulls/\d+/reviews)$", target):
        fields = dict(a.split("=", 1) for flag, a in zip(argv, argv[1:]) if flag in ("-f", "-F", "--raw-field", "--field"))
        if "/statuses/" in target:
            row = {"sha": target.rsplit("/", 1)[1], "context": fields.get("context"), "state": fields.get("state"),
                   "created_at": "2026-12-21T00:00:00Z", "target_url": None, "creator": {"login": data["login"]}}
            data.setdefault("statuses", []).append(row)
        else:
            number = target.split("/")[-2]
            row = {"id": 1, "state": "APPROVED" if fields.get("event") == "APPROVE" else "COMMENTED",
                   "commit_id": fields.get("commit_id"), "user": {"login": data["login"]}, "body": fields.get("body", ""),
                   "submitted_at": "2026-12-21T00:00:00Z"}
            data.setdefault("reviews", {}).setdefault(number, []).append(row)
        save(data)
        print(json.dumps(row))
        return 0
    if argv[:1] == ["api"] and "DELETE" in argv and "/labels/" in " ".join(argv):
        path = next(a for a in argv if a.startswith("repos/"))
        number = re.search(r"/issues/(\d+)/labels/", path).group(1)
        labels = data["prs"][number]["labels"]
        if path.rsplit("/", 1)[1].replace("%2F", "/") in labels:
            labels.remove(path.rsplit("/", 1)[1].replace("%2F", "/"))
        save(data)
        print("[]")
        return 0
    if argv[:1] == ["api"]:
        if data.get("claim_refusals") and "/pulls/" + next(iter(data["prs"])) in " ".join(argv):
            data["claim_refusals"] -= 1  # the shared claim is refused once, then answered
            save(data)
            print("stand-in gh: the claim request was refused", file=sys.stderr)
            return 1
        if any(a.endswith("/protection/required_status_checks") for a in argv):
            print("gh: Branch not protected (HTTP 404)", file=sys.stderr)
            return 1
        answer = answer_api(data, argv[1:])
        if answer is None:
            print(f"stand-in gh has no answer for: {' '.join(argv)}", file=sys.stderr)
            return 2
        if "-i" not in argv and "--include" not in argv:
            answer = answer.split("\n\n", 1)[1]  # without -i, gh prints the JSON body only
        if "--slurp" in argv:
            answer = "[" + answer + "]"  # --paginate --slurp: one array per page
        print(answer)
        return 0
    if argv[:2] == ["pr", "view"]:
        if data.get("corrupt_views"):
            data["corrupt_views"] -= 1
            save(data)
            print("stand-in gh: body is not JSON")
            return 0
        print(json.dumps(view(data, argv[2])))
        return 0
    if argv[:2] == ["pr", "list"]:
        print(json.dumps([view(data, number) for number in data["prs"]]))
        return 0
    if argv[:2] == ["pr", "edit"]:
        labels = data["prs"][argv[2]]["labels"]
        for flag, value in zip(argv, argv[1:]):
            if flag == "--add-label" and value not in labels:
                labels.append(value)
            elif flag == "--remove-label" and value in labels:
                labels.remove(value)
    elif argv[:2] == ["pr", "merge"]:  # refused like GitHub: a moved head, no approval of this head, or a check that is not green
        pr, wanted = data["prs"][argv[2]], argv[argv.index("--match-head-commit") + 1]
        approved = {row["commit_id"] for row in data.get("reviews", {}).get(argv[2], []) if row["state"] == "APPROVED"}
        if wanted != head_of(data, pr["headRefName"]) or wanted not in approved or set(pr["checks"].values()) != {"SUCCESS"}:
            print("stand-in gh: the base branch policy prohibits the merge", file=sys.stderr)
            return 1
        merge(data, argv[2])
    elif argv[:2] == ["pr", "review"]:
        data.setdefault("approvals", []).append(int(argv[2]))
    elif argv[:2] == ["pr", "comment"]:
        data.setdefault("comments", []).append(int(argv[2]))
    elif "list" in argv:
        print("[]")
        return 0
    else:
        print(f"stand-in gh has no answer for: {' '.join(argv)}", file=sys.stderr)
        return 2
    save(data)
    return 0


try:
    code = main(sys.argv[1:])
except Exception:
    import traceback
    with (STATE.parent / "gh-errors.log").open("a", encoding="utf-8") as f:
        f.write(" ".join(sys.argv[1:]) + "\n" + traceback.format_exc() + "\n")
    raise
sys.exit(code)
'''

AGENT_STUB = r'''#!/usr/bin/env python3
"""Stand-in agent for one role. Calls no model: it writes its own verdict, or commits one file, from a script file.

Usage: fake_agent.py ROLE BRIEF. script-ROLE.txt holds words, one consumed per call; an empty script takes the default.
calls.jsonl logs every call. While block-ROLE exists the call holds (it writes started-ROLE, then polls for
release-ROLE); the Docker test kills the container there.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ME = Path(__file__).resolve().parent
ROLE = sys.argv[1]
OUT = Path(sys.argv[2]).resolve().parent


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()


def next_word(default):
    script = ME / f"script-{ROLE}.txt"
    words = script.read_text().split() if script.exists() else []
    if not words:
        return default
    script.write_text("\n".join(words[1:]) + "\n")
    return words[0]


with (ME / "calls.jsonl").open("a") as log:
    log.write(json.dumps({"role": ROLE, "pid": os.getpid(), "cwd": os.getcwd(), "out": str(OUT)}) + "\n")
if (ME / f"block-{ROLE}").exists():
    (ME / f"block-{ROLE}").unlink()
    (ME / f"started-{ROLE}").write_text(str(os.getpid()))
    deadline = time.time() + 180
    while not (ME / f"release-{ROLE}").exists():
        if time.time() > deadline:
            sys.exit(3)
        time.sleep(0.2)
if ROLE in ("review", "gate"):
    verdict = next_word("PASS")
    lines = [verdict, f"head {git('rev-parse', 'HEAD')}"]
    if verdict == "FAIL":
        lines.append("- [major] the stand-in reviewer asks for one change")
    (OUT / "verdict.md").write_text("\n".join(lines) + "\n")
elif ROLE == "fix" and next_word("nothing") == "commit":
    (Path.cwd() / "fixed.txt").write_text("stand-in fix\n")
    git("add", "fixed.txt")
    git("commit", "-q", "-m", "fix: stand-in fixer")
    (OUT / "fix-report.md").write_text("The stand-in fixer made the change.\nFIXED\n")
elif ROLE == "escalate":
    (OUT / "decision.md").write_text("ESCALATE\nThe person should review this PR.\n")
sys.exit(0)
'''

NOTIFY_STUB = '#!/bin/sh\necho "$*" >> "$RECOVERY_NOTIFY_LOG"\n'

SSH_STUB = r'''#!/usr/bin/env python3
"""Stand-in ssh for the origin URL: git runs this instead of ssh, and it serves the local bare origin."""
import os
import sys

service = sys.argv[-1].split()[0].removeprefix("git-")  # git-upload-pack or git-receive-pack, from git's request
os.execvp("git", ["git", service, os.environ["RECOVERY_ORIGIN"]])
'''


def result(proc):
    """The outcome the real run printed last: its RESULT line."""
    text = ((proc.stdout or "") + (proc.stderr or "")) if proc else ""
    found = re.findall(r"^RESULT: (.+)$", text, re.MULTILINE)
    listed = re.findall(r"\(%d, '([A-Z-]+)'\)" % PR, found[-1]) if found else []  # `resume` prints one pair per PR
    return listed[-1] if listed else (found[-1].split()[0] if found else None)


def tail(proc: subprocess.CompletedProcess | None) -> str:
    if proc is None:
        return "(no run)"
    text = (proc.stdout or "") + (proc.stderr or "")
    return "\n".join(f"| {line}" for line in text.splitlines()[-25:])


def wait_for(path: Path, proc: subprocess.Popen, what: str) -> None:
    deadline = time.monotonic() + TIMEOUT
    while not path.exists():
        if proc.poll() is not None:
            raise AssertionError(f"the container exited before {what}")
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(POLL)


class Sandbox:
    """One scenario's private folder. Every path a run touches sits inside it, at the same absolute path in Docker."""

    def __init__(self, label: str, *, max_agent_runs_per_pr: int | None = None) -> None:
        self.root = Path(tempfile.mkdtemp(prefix=f"pr-chain-recovery-{label}-")).resolve()
        self.last: subprocess.CompletedProcess | None = None  # the most recent real run, shown when a check fails
        self.finalization_heartbeat = False
        self.home, self.bin, self.agent = (self.root / name for name in ("home", "bin", "agent"))
        self.work, self.wt, self.lanes, self.guard = (self.root / name for name in ("work", "wt", "lanes", "guard"))
        for folder in (self.home, self.bin, self.agent, self.work, self.wt, self.lanes, self.guard):
            folder.mkdir()
        self.origin, self.checkout = self.root / "origin.git", self.root / "checkout"
        self.gh_state, self.gh_log = self.root / "gh-state.json", self.root / "gh-calls.jsonl"
        self.notify_log = self.root / "notify.log"
        self.gitconfig = self.home / ".gitconfig"
        self.gitconfig.write_text("[user]\n\tname = fixture\n\temail = fixture@example.invalid\n"
                                  "[safe]\n\tdirectory = *\n", encoding="utf-8")
        self._stubs()
        self._repos()
        settings = json.loads((HERE / "test-settings.json").read_text(encoding="utf-8"))
        if max_agent_runs_per_pr is not None:
            settings["limits"] = {"max_agent_runs_per_pr": max_agent_runs_per_pr}
        settings["repo"]["checkout"] = str(self.checkout)
        settings["paths"] = {"work": str(self.work), "worktree_root": str(self.wt), "lane_root": str(self.lanes)}
        settings["notify"] = {"command": "notify-stub"}
        self.config = fixture_config.make(settings)
        self.config_dir = Path(self.config).parent
        models_file = self.config_dir / "models.json"  # the program reads its named commands from this file
        models = json.loads(models_file.read_text(encoding="utf-8"))
        agent = f"python3 -B {self.agent / 'fake_agent.py'}"
        models["commands"].update({
            "review": f"{agent} review <brief.md>",
            "fix": f"{agent} fix <brief.md>",
            "escalate": f"{agent} escalate <brief.md>",
        })
        models_file.write_text(json.dumps(models, indent=2), encoding="utf-8")
        self.gh_write({"login": "bot", "repo": REPO, "origin": str(self.origin), "corrupt_views": 0,
                       "claim_refusals": 0, "prs": {str(PR): {
                           "title": "fixture change", "state": "OPEN", "author": "owner", "headRefName": BRANCH,
                           "labels": [], "checks": {name: "PENDING" for name in CHECKS}}}})

    def _stubs(self) -> None:
        for name, source in (("gh", GH_STUB), ("fake_agent.py", AGENT_STUB), ("notify-stub", NOTIFY_STUB),
                             ("git-ssh-local", SSH_STUB)):
            target = self.bin / name if name != "fake_agent.py" else self.agent / name
            target.write_text(source, encoding="utf-8")
            target.chmod(0o755)

    def git(self, *args: str, repo: Path | None = None) -> str:
        cmd = ["git", *(["-C", str(repo)] if repo else []), *args]
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.home), "LANG": "C.UTF-8",
               "GIT_CONFIG_GLOBAL": str(self.gitconfig), "GIT_CONFIG_NOSYSTEM": "1"}
        return subprocess.run(cmd, env=env, capture_output=True, text=True, check=True, cwd=self.root).stdout.strip()

    def _repos(self) -> None:
        self.git("init", "-q", "--bare", "-b", "main", str(self.origin))
        seed = self.root / "seed"
        self.git("init", "-q", "-b", "main", str(seed))
        (seed / "README.md").write_text("fixture repo\n", encoding="utf-8")
        self.git("add", "README.md", repo=seed)
        self.git("commit", "-q", "-m", "docs: fixture main", repo=seed)
        self.git("push", "-q", str(self.origin), "main", repo=seed)
        self.git("checkout", "-q", "-b", BRANCH, repo=seed)
        (seed / "feature.txt").write_text("feature\n", encoding="utf-8")
        self.git("add", "feature.txt", repo=seed)
        self.git("commit", "-q", "-m", "feat: fixture change", repo=seed)
        self.git("push", "-q", str(self.origin), BRANCH, repo=seed)
        self.git("clone", "-q", str(self.origin), str(self.checkout))
        self.git("remote", "set-url", "origin", GITHUB_URL, repo=self.checkout)  # shared mode wants a GitHub origin

    def env(self, path: str, hours_later: float = 0) -> dict:
        """`hours_later` moves the clock the run reads: a rest ends, a claim goes stale, a cached GitHub answer expires."""
        clock = self.root / f"clock-{hours_later}"
        clock.mkdir(exist_ok=True)
        sitecustomize = (
            f"import sys, time\n_now, _ticks, _ahead = time.time, time.monotonic, [{hours_later * 3600}]\n"
            "time.time = lambda: _now() + _ahead[0]\ntime.monotonic = lambda: _ticks() + _ahead[0]\n"
            # The landing helper gives a merge bot four minutes before it merges itself: those 15-second waits move its clock
            # instead. Short waits stay real: `subprocess` polls with them, and a skipped poll would use up its time limit.
            "_sleep = time.sleep\n"
            "def _wait(seconds):\n"
            "    if seconds < 3: return _sleep(seconds)\n"
            "    _ahead[0] += seconds\n"
            "if any(arg.endswith('land_pr.py') for arg in sys.orig_argv): time.sleep = _wait\n"
        )
        if self.finalization_heartbeat:
            sitecustomize += f"""
import os
if (os.environ.get("RECOVERY_FINALIZATION_HEARTBEAT") == "1" and sys.argv
        and sys.argv[0].endswith("/bin/pr-chain")):
    sys.path.insert(0, {str(ROOT / "chain")!r})
    from shared_authority import CLAIM_REF_PREFIX, ClaimLifecycle, GitPushRefStore, RefStoreError, SharedAuthority
    _original_compare_and_swap = GitPushRefStore.compare_and_swap
    _injected_finalization_heartbeat = False
    def _compare_and_swap_with_heartbeat(store, updates, *, allowed_refs=()):
        global _injected_finalization_heartbeat
        if not _injected_finalization_heartbeat:
            for _ref, (_expected, target) in updates.items():
                if target is None or not _ref.startswith(CLAIM_REF_PREFIX + "/"):
                    continue
                try:
                    record = store.read_record(target)
                except RefStoreError:
                    continue
                if (record.resource.kind.value == "pr" and record.resource.number == {PR}
                        and record.lifecycle is ClaimLifecycle.RELEASED):
                    _injected_finalization_heartbeat = True
                    SharedAuthority(store, verify_delay_seconds=0).heartbeat(
                        record.resource, record.generation, record.run_id, stage="finalizing"
                    )
                    open(os.environ["RECOVERY_RACE_MARKER"], "w", encoding="utf-8").write("heartbeat\\n")
                    break
        return _original_compare_and_swap(store, updates, allowed_refs=allowed_refs)
    GitPushRefStore.compare_and_swap = _compare_and_swap_with_heartbeat
"""
        (clock / "sitecustomize.py").write_text(sitecustomize, encoding="utf-8")
        return {"PYTHONPATH": str(clock), "PATH": path, "HOME": str(self.home), "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
                "GIT_CONFIG_GLOBAL": str(self.gitconfig), "GIT_CONFIG_NOSYSTEM": "1", "GH_TOKEN": "not-a-token",
                "PR_CHAIN_CONFIG": self.config,
                "KIT_WORK": str(self.work), "PR_CHAIN_WT_ROOT": str(self.wt), "PR_CHAIN_STATE_DIR": str(self.guard),
                "RECOVERY_GH_STATE": str(self.gh_state), "RECOVERY_GH_LOG": str(self.gh_log),
                "RECOVERY_NOTIFY_LOG": str(self.notify_log), "RECOVERY_ORIGIN": str(self.origin),
                "RECOVERY_FINALIZATION_HEARTBEAT": "1" if self.finalization_heartbeat else "0",
                "RECOVERY_RACE_MARKER": str(self.root / "heartbeat-raced"),
                "GIT_SSH_COMMAND": str(self.bin / "git-ssh-local")}

    def run_host(self, args: list[str] = CHAIN_ARGS, *, hours_later: float = 0) -> subprocess.CompletedProcess:
        """One real run as a child process on this host."""
        cmd = [sys.executable, "-B", str(ROOT / "bin" / "pr-chain"), *args]
        path = os.pathsep.join([str(self.bin), os.path.dirname(sys.executable), "/usr/bin", "/bin"])
        self.last = subprocess.run(cmd, cwd=self.root, env=self.env(path, hours_later), capture_output=True, text=True,
                                   timeout=TIMEOUT, check=False)
        return self.last

    def docker_cmd(self, name: str, hours_later: float) -> list[str]:
        """One real run inside a fresh container: repo read-only, this sandbox and its config folder read-write."""
        mounts = ["-v", f"{ROOT}:{ROOT}:ro", "-v", f"{self.root}:{self.root}", "-v", f"{self.config_dir}:{self.config_dir}"]
        env = [arg for key, value in self.env(f"{self.bin}:{CONTAINER_PATH}", hours_later).items() for arg in ("-e", f"{key}={value}")]
        return ["docker", "run", "--rm", "--name", name, "--network", "none",
                "--user", f"{os.getuid()}:{os.getgid()}", *mounts, *env, "-w", str(self.root),
                IMAGE, "python3", "-B", str(ROOT / "bin" / "pr-chain"), *CHAIN_ARGS]

    def start_docker(self, name: str, hours_later: float) -> subprocess.Popen:
        with (self.root / f"{name}.log").open("w", encoding="utf-8") as log:
            return subprocess.Popen(self.docker_cmd(name, hours_later), stdout=log, stderr=subprocess.STDOUT)

    def run_docker(self, *, hours_later: float) -> subprocess.CompletedProcess:
        """One real run in a new container, to its end. A run that takes too long is stopped and shows its last lines."""
        name = f"recovery-pickup-{uuid.uuid4().hex[:10]}"
        proc = self.start_docker(name, hours_later)
        try:
            rc = proc.wait(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "kill", name], capture_output=True, check=False)
            proc.wait(timeout=TIMEOUT)
            rc = None
        run = subprocess.CompletedProcess(proc.args, rc, (self.root / f"{name}.log").read_text(encoding="utf-8"), "")
        if rc is None:
            raise AssertionError(f"the container did not end within {TIMEOUT} s" + tail(run))
        return run

    def gh_read(self) -> dict:
        return json.loads(self.gh_state.read_text(encoding="utf-8"))

    def gh_write(self, data: dict) -> None:
        self.gh_state.write_text(json.dumps(data, indent=1), encoding="utf-8")

    def gh_update(self, *, checks: str | None = None, corrupt_views: int | None = None,
                  claim_refusals: int | None = None, connection_lost: bool | None = None,
                  updated: str | None = None) -> None:
        data = self.gh_read()
        if updated is not None:
            data["prs"][str(PR)]["updatedAt"] = updated
        if connection_lost is not None:
            data["connection_lost"] = connection_lost
        if checks is not None:
            data["prs"][str(PR)]["checks"] = {name: checks for name in CHECKS}
        if corrupt_views is not None:
            data["corrupt_views"] = corrupt_views
        if claim_refusals is not None:
            data["claim_refusals"] = claim_refusals
        self.gh_write(data)

    def merges(self) -> list:
        return self.gh_read().get("merges", [])

    def labels(self) -> list:
        return self.gh_read()["prs"][str(PR)]["labels"]

    def state_file(self) -> Path:
        return self.work / "prs" / str(PR) / "STATE.json"

    def state(self) -> dict:
        path = self.state_file()
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def round_verdict(self, folder: str) -> Path:
        return self.work / "prs" / str(PR) / folder / "verdict.md"

    def script(self, role: str, *words: str) -> None:
        (self.agent / f"script-{role}.txt").write_text("\n".join(words) + "\n", encoding="utf-8")

    def calls(self, role: str) -> list:
        path = self.agent / "calls.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
        return [row for row in rows if row["role"] == role]

    def hold(self, role: str) -> None:
        (self.agent / f"block-{role}").touch()

    def marker(self, name: str) -> Path:
        return self.agent / name

    def head(self) -> str:
        return self.git("rev-parse", f"refs/heads/{BRANCH}", repo=self.origin)

    def close(self) -> None:
        if os.environ.get("RECOVERY_KEEP") != "1":  # RECOVERY_KEEP=1 keeps the folder for inspection
            shutil.rmtree(self.root, ignore_errors=True)


@unittest.skipUnless(os.environ.get("RECOVERY_E2E") == "1",
                     "takes minutes: set RECOVERY_E2E=1 (the `recovery` job in ci.yml runs it)")
class RealProgramRecovery(unittest.TestCase):
    """Each stop is reached by the real program, and a later real run continues from it."""

    def setUp(self) -> None:
        cap = 0 if self._testMethodName == "test_finalization_heartbeat_then_removed_label_restarts_next_lap" else None
        self.sb = Sandbox(
            re.sub(r"[^a-z]+", "-", self._testMethodName.removeprefix("test_"))[:24],
            max_agent_runs_per_pr=cap,
        )
        self.addCleanup(self.sb.close)

    def test_recovery_retry_continues_once_the_claim_is_answered(self) -> None:
        sb = self.sb
        sb.gh_update(checks="SUCCESS", claim_refusals=1)
        first = sb.run_host()
        self.assertEqual(result(first), "RECOVERY-RETRY", tail(first))
        second = sb.run_host()
        self.assertEqual(result(second), "MERGED", tail(second))
        self.assertEqual(sb.merges(), [PR])

    def test_recovery_retry_in_an_old_saved_workflow_is_taken_by_the_next_pass(self) -> None:
        """#748: a run started by number always goes on; only `resume` shows whether the loop takes the PR up again."""
        sb = self.sb
        workflow = sb.config_dir / "workflow.json"
        data = json.loads(workflow.read_text(encoding="utf-8"))
        data["end_states"]["RECOVERY-RETRY"] = {
            "group": "waiting", "exit_by": "automatic retry after connectivity or safe reconciliation"}
        workflow.write_text(json.dumps(data), encoding="utf-8")
        sb.gh_update(checks="SUCCESS")
        sb.wt.chmod(0o500)  # the machine cannot make a worktree, so the review step raises
        first = sb.run_host()
        sb.wt.chmod(0o755)
        self.assertEqual(result(first), "RECOVERY-RETRY", tail(first))
        second = sb.run_host(RESUME_ARGS, hours_later=1)
        self.assertEqual(result(second), "MERGED", tail(second))
        self.assertEqual(sb.merges(), [PR])

    def test_finalization_heartbeat_then_removed_label_restarts_next_lap(self) -> None:
        sb = self.sb
        sb.gh_update(checks="SUCCESS")
        sb.finalization_heartbeat = True

        first = sb.run_host()

        self.assertTrue((sb.root / "heartbeat-raced").exists(), tail(first))
        self.assertEqual(result(first), "NEEDS-PERSON", tail(first))
        self.assertIn("chain/needs-person", sb.labels())
        sb.finalization_heartbeat = False

        data = sb.gh_read()
        data["prs"][str(PR)]["labels"].remove("chain/needs-person")
        data["issue_events"] = {str(PR): [{
            "event": "unlabeled",
            "label": {"name": "chain/needs-person"},
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 60)),
        }]}
        sb.gh_write(data)
        with (sb.work / "ledger.jsonl").open("a", encoding="utf-8") as ledger:
            ledger.write(json.dumps({"pr": PR, "stage": "agent-runs-granted", "cap": 24}) + "\n")

        second = sb.run_host()

        self.assertEqual(result(second), "MERGED", tail(second))
        self.assertEqual(sb.merges(), [PR])

    def test_waiting_ci_continues_on_a_later_run(self) -> None:
        sb = self.sb
        sb.gh_update(checks="PENDING")
        first = sb.run_host()
        self.assertEqual(result(first), "WAITING-CI", tail(first))
        self.assertEqual(sb.merges(), [], "run 1 merged the PR while its checks were pending")
        sb.gh_update(checks="SUCCESS")
        second = sb.run_host(RESUME_ARGS, hours_later=1)
        self.assertEqual(result(second), "MERGED", tail(second))
        self.assertEqual(sb.merges(), [PR])

    def test_lost_connection_continues_on_a_later_run(self) -> None:
        sb = self.sb
        sb.gh_update(checks="SUCCESS", connection_lost=True)
        head_before = sb.head()
        first = sb.run_host()
        self.assertEqual(result(first), "RECOVERY-RETRY", tail(first))
        sb.gh_update(connection_lost=False)
        # Run 1 could not record its end, so its claim still looks live. It is taken over only after three missed
        # heartbeats (45 minutes), which keeps two runs from working on one pull request.
        early = sb.run_host()
        self.assertEqual(result(early), "RECOVERY-RETRY", tail(early))
        self.assertEqual(sb.merges(), [], "the claim was taken over while it could still be live")
        later = sb.run_host(hours_later=1)
        self.assertEqual(result(later), "MERGED", tail(later))
        self.assertEqual(sb.head(), head_before, "the later run moved the PR head; a retry at the same head must not")
        self.assertEqual(sb.merges(), [PR])

    def test_land_stopped_continues_on_a_later_run(self) -> None:
        sb = self.sb
        sb.gh_update(checks="SUCCESS", corrupt_views=1)  # the landing helper gets one answer that is not JSON
        first = sb.run_host()
        self.assertEqual(result(first), "LAND-STOPPED", tail(first))
        self.assertEqual(sb.merges(), [], "run 1 merged the PR although its landing stopped")
        sb.gh_update(updated="2099-01-01T00:00:00Z")  # a refused landing waits until someone changes the PR on GitHub
        second = sb.run_host(RESUME_ARGS)
        self.assertEqual(result(second), "MERGED", tail(second))
        self.assertEqual(sb.merges(), [PR])

    def test_resting_continues_after_the_rest_clears(self) -> None:
        sb = self.sb
        sb.gh_update(checks="SUCCESS")
        sb.script("review", "FAIL")
        sb.script("fix", "nothing")
        first = sb.run_host()
        self.assertEqual(result(first), "RESTING", tail(first))
        self.assertGreater(float(sb.state().get("rest_until") or 0), time.time(), "rest_until is not in the future")
        sb.script("fix", "commit")
        second = sb.run_host(hours_later=2)  # the first rest lasts one hour; the head did not move
        if result(second) == "WAITING-CI":  # the fix is a new head, and a GitHub answer is reused for 15 seconds
            second = sb.run_host(RESUME_ARGS, hours_later=3)
        self.assertEqual(result(second), "MERGED", tail(second))
        self.assertEqual(sb.merges(), [PR])


def ensure_image() -> None:
    """python:3.14-slim plus git. The slim image has no git, and the chain runs git in every stage."""
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False).returncode == 0:
        return
    context = Path(tempfile.mkdtemp(prefix="pr-chain-recovery-image-"))
    (context / "Dockerfile").write_text(
        "FROM python:3.14-slim\n"
        "RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*\n",
        encoding="utf-8")
    try:
        subprocess.run(["docker", "build", "-q", "-t", IMAGE, str(context)], check=True, capture_output=True,
                       text=True, timeout=TIMEOUT)
    finally:
        shutil.rmtree(context, ignore_errors=True)


@unittest.skipUnless(os.environ.get("RECOVERY_DOCKER") == "1",
                     "needs a Docker daemon: set RECOVERY_DOCKER=1 (containers run with --network none)")
class RealProgramKill(unittest.TestCase):
    def setUp(self) -> None:
        self.sb = Sandbox("kill")
        self.addCleanup(self.sb.close)
        ensure_image()

    def test_killed_review_is_picked_up_by_the_next_container(self) -> None:
        sb = self.sb
        sb.gh_update(checks="PENDING")
        first = sb.run_host()
        self.assertEqual(result(first), "WAITING-CI", tail(first))
        sb.gh_update(checks="SUCCESS")
        sb.hold("review")
        victim_name = f"recovery-kill-{uuid.uuid4().hex[:10]}"
        victim = sb.start_docker(victim_name, hours_later=1)
        try:
            wait_for(sb.marker("started-review"), victim, "the review agent to start in the container")
            subprocess.run(["docker", "kill", victim_name], check=True, capture_output=True, text=True)
            rc = victim.wait(timeout=TIMEOUT)
        finally:
            subprocess.run(["docker", "kill", victim_name], capture_output=True, text=True, check=False)
            victim.wait(timeout=TIMEOUT)
        self.assertNotEqual(rc, 0, "the killed container exited cleanly")
        self.assertEqual(sb.merges(), [], "PR merged inside the killed run")
        self.assertFalse(sb.round_verdict("r1-review").exists(), "the killed review had already written its verdict")
        # Right after the kill the claim may still be live, so a new container must leave the pull request alone.
        early = sb.run_docker(hours_later=1)
        self.assertEqual(result(early), "RECOVERY-RETRY", tail(early))
        pickup = sb.run_docker(hours_later=2)
        self.assertEqual(result(pickup), "MERGED", tail(pickup))
        # The killed review counts as a round: the pickup reviews again in round 2, and only that review approved the merge.
        reviews = sb.calls("review")
        self.assertEqual(len(reviews), 2, f"review agent ran {len(reviews)} times, want 2")
        self.assertFalse(sb.round_verdict("r1-review").exists(), "the killed review left a verdict")
        self.assertEqual(sb.round_verdict("r2-review").read_text(encoding="utf-8").splitlines()[0], "PASS")
        self.assertEqual(sb.merges(), [PR])


if __name__ == "__main__":
    unittest.main()
