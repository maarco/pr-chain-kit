"""Start the kit's board against isolated, seeded data for a UI review."""
import argparse
import base64
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

STATES = ("BUILDING", "REVIEWING", "FIXING", "AUDITING", "UI-REVIEW", "AWAIT-HUMAN", "CI", "MERGING")
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/X9sAAAAASUVORK5CYII=")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def gh_data():
    prs = []
    for number, state in enumerate(STATES, 541):
        prs.append({"number": number, "title": f"Board fixture: {state.lower()}", "author": {"login": "contributor"},
                    "headRefName": f"fixture/{number}", "baseRefName": "main", "headRefOid": f"{number:040x}",
                    "isDraft": False, "state": "OPEN", "mergeStateStatus": "CLEAN", "reviewDecision": "REVIEW_REQUIRED",
                    "labels": [], "updatedAt": f"2026-11-{29 - (number - 541):02d}T12:00:00Z", "createdAt": "2026-11-01T12:00:00Z",
                    "additions": 18 + number % 9, "deletions": 3, "changedFiles": 2,
                    "statusCheckRollup": [{"name": "ci", "status": "COMPLETED", "conclusion": "SUCCESS"}],
                    "files": [{"path": "src/board.html", "additions": 18, "deletions": 3}], "commits": [], "comments": [], "reviews": [],
                    "closingIssuesReferences": [], "url": f"https://example.invalid/pull/{number}"})
    issues = [{"number": n, "title": title, "author": {"login": "contributor"}, "labels": [], "state": "OPEN",
               "stateReason": "", "assignees": [], "updatedAt": "2026-11-29T12:00:00Z", "createdAt": "2026-11-20T12:00:00Z",
               "closedAt": None, "closedByPullRequestsReferences": [], "body": "Seeded board fixture issue.",
               "comments": [], "milestone": None, "url": f"https://example.invalid/issues/{n}"}
              for n, title in ((54, "Add the board UI stack"), (53, "Improve review summaries"), (52, "Track chain activity"))]
    return prs, issues


def seed(work, python_executable):
    prs, issues = gh_data()
    for i, (pr, state) in enumerate(zip(prs, STATES)):
        n = pr["number"]
        pdir = work / "prs" / str(n)
        pdir.mkdir(parents=True, exist_ok=True)
        status = "AWAIT-HUMAN" if state == "AWAIT-HUMAN" else state
        record = {"pr": n, "status": status, "round": 1, "head": pr["headRefOid"], "title": pr["title"], "updated_at": pr["updatedAt"]}
        if status == "AWAIT-HUMAN":
            record["gate_head"] = pr["headRefOid"]
            record["gate_comment"] = 1
            shots = pdir / "r1-ui" / "shots"
            shots.mkdir(parents=True, exist_ok=True)
            (shots / "board.png").write_bytes(PNG)
            (shots.parent / "ui-verdict.md").write_text("PASS\nFixture UI review passed.\n")
        (pdir / "STATE.json").write_text(json.dumps(record, indent=2) + "\n")
    work.mkdir(parents=True, exist_ok=True)
    (work / "ledger.jsonl").write_text("\n".join(json.dumps({"pr": pr["number"], "stage": "agent", "role": "review", "model": "fixture",
                                                           "ts": f"2026-11-29T{10 + i:02d}:20:00", "tokens": 1200 + i * 100,
                                                           "input_tokens": 900 + i * 50, "output_tokens": 300 + i * 50})
                                                for i, pr in enumerate(prs)) + "\n")
    (work / "logs").mkdir(exist_ok=True)
    (work / "logs" / "loop.log").write_text("Board UI fixture is ready.\n")
    fixture = work / "gh-fixture.json"
    fixture.write_text(json.dumps({"prs": prs, "issues": issues}, indent=2) + "\n")
    shim = work / "bin"
    shim.mkdir(exist_ok=True)
    gh = shim / "gh"
    # The board reads lists through chain/github.py: REST with headers (`api -i <path>`), one GraphQL links query,
    # `api user` for the login. Answer those from the same fixture, in GitHub's REST shapes.
    gh_code = '''import json, os, re, sys
data=json.load(open(os.environ["KIT_GH_FIXTURE"]))
args=sys.argv[1:]
def rest_pr(p):
    return {"number": p["number"], "title": p["title"], "body": "", "state": "open", "draft": p["isDraft"],
            "user": {"login": p["author"]["login"]}, "labels": p["labels"], "updated_at": p["updatedAt"],
            "head": {"ref": p["headRefName"], "sha": p["headRefOid"], "repo": {"full_name": "fixture/board"}},
            "base": {"ref": p["baseRefName"], "repo": {"full_name": "fixture/board"}}, "mergeable_state": "clean"}
def rest(path):
    m = re.search(r"/pulls/(\\d+)", path); n = int(m.group(1)) if m else None
    pr = next((x for x in data["prs"] if x["number"] == n), None)
    if "/check-runs" in path: return {"total_count": 1, "check_runs": [{"name": "ci", "status": "completed", "conclusion": "success", "id": 1}]}
    if path.split("?")[0].endswith("/status"): return {"total_count": 0, "statuses": []}
    if "/files" in path: return [{"filename": f["path"], "additions": f["additions"], "deletions": f["deletions"]} for f in pr["files"]]
    if "/pulls/" in path: return rest_pr(pr)
    if "/pulls?" in path: return [rest_pr(x) for x in data["prs"]] if "state=open" in path else []
    if "/issues?" in path:
        return [{"number": i["number"], "title": i["title"], "state": "open", "labels": i["labels"], "assignees": [],
                 "user": i["author"], "created_at": i["createdAt"], "updated_at": i["updatedAt"]} for i in data["issues"]] if "state=open" in path else []
    return {}
if args[:2] == ["auth", "token"]: raise SystemExit(1)
if args[:2] == ["api", "user"]: print("fixture"); raise SystemExit
if args[:2] == ["api", "rate_limit"]: print(json.dumps({"resources": {}})); raise SystemExit
if args[:2] == ["api", "graphql"]:
    nodes = [{"number": x["number"], "reviewDecision": x["reviewDecision"], "mergeStateStatus": x["mergeStateStatus"],
              "closingIssuesReferences": {"nodes": []}} for x in data["prs"]]
    print(json.dumps({"data": {"repository": {"pullRequests": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}}}))
    raise SystemExit
if args[:1] == ["api"] and "-i" in args:
    print("HTTP/2.0 200 OK\\r\\n\\r\\n" + json.dumps(rest(args[-1]))); raise SystemExit
if args[:2] == ["pr", "list"]: out=data["prs"]
elif args[:2] == ["issue", "list"]: out=data["issues"]
elif args[:2] == ["pr", "view"]:
    n=int(args[2]); out=next((x for x in data["prs"] if x["number"]==n), {})
elif args[:2] == ["issue", "view"]:
    n=int(args[2]); out=next((x for x in data["issues"] if x["number"]==n), {})
elif args[:2] == ["pr", "diff"]: print(""); raise SystemExit
else: out=[]
print(json.dumps(out))
'''
    gh.write_text(f"#!/bin/sh\nexec {shlex.quote(python_executable)} -B -c {shlex.quote(gh_code)} \"$@\"\n")
    gh.chmod(0o755)


def up(args):
    wt, root = Path(args.wt).resolve(), Path(args.dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    work = root / "fixture-work"
    seed(work, args.python)
    port = free_port()
    # The board runs on a configuration folder built from this worktree's stock settings.
    sys.path.insert(0, str(wt / "chain"))
    import shared_config
    import tomllib
    shutil.rmtree(root / "config", ignore_errors=True)
    manifest = shared_config.create_manifest(root / "config", wt, tomllib.loads((wt / "pr-chain.toml").read_text(encoding="utf-8")))
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("KIT_", "PR_CHAIN_", "GH_", "GITHUB_"))}
    env.update(HOME=str(root / "home"), KIT_WORK=str(work), KIT_CHECKOUT=str(wt), KIT_REPO="fixture/board",
               KIT_GH_FIXTURE=str(work / "gh-fixture.json"), PR_CHAIN_CONFIG=str(manifest),
               PATH=str(work / "bin") + os.pathsep + os.environ.get("PATH", ""))
    (root / "home").mkdir(exist_ok=True)
    log = (root / "board.log").open("w")
    proc = subprocess.Popen([args.python, "-B", str(wt / "bin" / "pr-chain-board"), str(port)], cwd=wt,
                            env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    (root / "board.pid").write_text(str(proc.pid))
    claim = work / "claims" / "546"
    claim.mkdir(parents=True, exist_ok=True)
    (claim / "pid").write_text(str(proc.pid))
    run = work / "prs" / "546" / "r1-review"
    run.mkdir(parents=True, exist_ok=True)
    (run / "brief.md").write_text("Board fixture review run with no output written yet.\n")
    url = f"http://127.0.0.1:{port}"
    for _ in range(1200):  # two minutes: a busy computer needs more than ten seconds to start the board (#837)
        if proc.poll() is not None:
            raise SystemExit((root / "board.log").read_text()[-2000:])
        try:
            urllib.request.urlopen(url, timeout=1).read(1)
        except (OSError, TimeoutError, urllib.error.URLError):
            time.sleep(0.1)
        else:
            # The board's first PR and issue reads go to GitHub (the fixture gh here) and take seconds on a busy host.
            # Make them before the URL is handed out, so no timed request and no first page load waits on them.
            try:
                for path in ("/api/prs?state=open", "/api/issues?state=open"):
                    urllib.request.urlopen(url + path, timeout=60).read()
            except OSError:
                proc.terminate()
                raise SystemExit("board could not read its fixture PR and issue lists")
            print(url)
            return
    proc.terminate()
    raise SystemExit("board did not start")


def down(args):
    root = Path(args.dir).resolve()
    try:
        pid = int((root / "board.pid").read_text())
        os.kill(pid, signal.SIGTERM)
        for _ in range(30):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
    except (OSError, ValueError):
        pass
    shutil.rmtree(root, ignore_errors=True)


ap = argparse.ArgumentParser()
subs = ap.add_subparsers(dest="command", required=True)
for name in ("up", "down"):
    p = subs.add_parser(name)
    p.add_argument("--dir", required=True)
    if name == "up":
        p.add_argument("--wt", required=True)
        p.add_argument("--python", default=sys.executable)
a = ap.parse_args()
{"up": up, "down": down}[a.command](a)
