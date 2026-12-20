#!/usr/bin/env python3
"""Tiny stateful gh substitute used only by test_shared_transport_cli.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote


def read_state():
    return json.loads(Path(os.environ["PR_CHAIN_TEST_GH_STATE"]).read_text())


def write_state(state):
    Path(os.environ["PR_CHAIN_TEST_GH_STATE"]).write_text(json.dumps(state))


def git(*args, cwd=None):
    return subprocess.run(["git", *map(str, args)], cwd=cwd, text=True, capture_output=True, check=True)


def output(value):
    print(value if isinstance(value, str) else json.dumps(value))


def configured_checks():
    raw = os.environ.get("KIT_CHECKS", "")
    if raw.startswith("json:"):
        try:
            parsed = json.loads(raw[5:])
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list) and all(isinstance(check, str) for check in parsed):
            return parsed
    return [check.strip() for check in raw.split(",") if check.strip()]


args = sys.argv[1:]
repo = os.environ.get("PR_CHAIN_TEST_REPO", "example-org/example-repo")
state = read_state() if Path(os.environ.get("PR_CHAIN_TEST_GH_STATE", "")).exists() else {}

if args[:2] == ["auth", "token"]:
    account = "controller"
    if "--user" in args:
        account = args[args.index("--user") + 1]
    output("fixture-" + account)
    raise SystemExit(0)

if args[:2] == ["api", "user"]:
    token = os.environ.get("GH_TOKEN", "fixture-controller")
    output({"login": token.removeprefix("fixture-")})
    raise SystemExit(0)

if args[:2] == ["pr", "view"]:
    row = state["pr"]
    if os.environ.get("PR_CHAIN_TEST_LANDING_MODE") == "retargeted":
        if state.get("viewed"):
            row["baseRefName"] = row["base"]["ref"] = "main"
        state["viewed"] = True
        write_state(state)
    if os.environ.get("PR_CHAIN_TEST_LANDING_MODE"):
        row = dict(row)
        existing = list(row.get("statusCheckRollup") or [])
        names = {check.get("name") or check.get("context") for check in existing}
        row["statusCheckRollup"] = existing + [
            {"name": name, "conclusion": "SUCCESS"} for name in configured_checks() if name not in names
        ]
    output(row)
    raise SystemExit(0)

if args[:2] == ["pr", "ready"]:
    state["pr"]["isDraft"] = False
    write_state(state)
    raise SystemExit(0)

if args[:2] == ["pr", "merge"]:
    call = args[:]
    state.setdefault("merge_calls", []).append(call)
    pinned = args[args.index("--match-head-commit") + 1]
    row = state["pr"]
    if os.environ.get("PR_CHAIN_TEST_LANDING_MODE") == "unconfirmed":
        write_state(state)
        print("request accepted")
        raise SystemExit(0)
    if os.environ.get("PR_CHAIN_TEST_LANDING_MODE") == "moved":
        moved = os.environ["PR_CHAIN_TEST_MOVED_HEAD"]
        row["headRefOid"] = moved
        row["head"]["sha"] = moved
        state.setdefault("merge_results", []).append({"pinned_head": pinned, "status": 422})
        write_state(state)
        print("HTTP 422: Head sha does not match", file=sys.stderr)
        raise SystemExit(1)
    if row["headRefOid"] != pinned:
        state.setdefault("merge_results", []).append({"pinned_head": pinned, "status": 422})
        write_state(state)
        print("HTTP 422: Head sha does not match", file=sys.stderr)
        raise SystemExit(1)
    bare = os.environ["PR_CHAIN_TEST_BARE"]
    branch = row["headRefName"]
    with tempfile.TemporaryDirectory(prefix="shared-land-merge-") as directory:
        git("clone", "--quiet", bare, directory)
        git("-C", directory, "config", "user.name", "fixture merge bot")
        git("-C", directory, "config", "user.email", "merge@example.invalid")
        git("-C", directory, "fetch", "--quiet", "origin",
            f"refs/heads/{branch}:refs/remotes/origin/{branch}")
        base = row["baseRefName"]
        git("-C", directory, "switch", "--quiet", "--detach", f"refs/remotes/origin/{base}")
        git("-C", directory, "merge", "--no-ff", "--no-edit", f"refs/remotes/origin/{branch}")
        merge = git("-C", directory, "rev-parse", "HEAD").stdout.strip()
        git("-C", directory, "push", "--quiet", "origin", f"HEAD:refs/heads/{base}")
    row.update(
        state="MERGED",
        merged=True,
        mergedBy={"login": "controller"},
        mergeCommit={"oid": merge},
    )
    state.setdefault("merge_results", []).append({"pinned_head": pinned, "status": 200, "merge_commit": merge})
    write_state(state)
    print(f"merge commit {merge}")
    raise SystemExit(0)

if args[:1] == ["api"] and len(args) > 1:
    method = "GET"
    endpoint_at = 1
    if len(args) > 2 and args[1] == "-X":
        method, endpoint_at = args[2], 3
    elif args[1].startswith("-"):
        endpoint_at = 1
        while endpoint_at < len(args) and args[endpoint_at].startswith("-"):
            flag = args[endpoint_at]
            endpoint_at += 1
            if flag in ("--jq", "-H", "-f", "-F") and endpoint_at < len(args):
                endpoint_at += 1
    endpoint = args[endpoint_at]
    encoded_base = quote(state["pr"]["baseRefName"], safe="")
    if endpoint == f"repos/{repo}/rules/branches/{encoded_base}":
        message = "Upgrade to GitHub Pro or make this repository public to enable this feature."
        print(json.dumps({"message": message}))
        print(f"gh: {message} (HTTP 403)", file=sys.stderr)
        raise SystemExit(1)
    if endpoint == f"repos/{repo}/branches/{encoded_base}/protection/required_status_checks":
        message = "Upgrade to GitHub Pro or make this repository public to enable this feature."
        print(json.dumps({"message": message}))
        print(f"gh: {message} (HTTP 403)", file=sys.stderr)
        raise SystemExit(1)
    if endpoint == f"repos/{repo}/pulls/{state.get('pr', {}).get('number')}":
        output(state["pr"])
        raise SystemExit(0)
    if endpoint == f"repos/{repo}/pulls/{state.get('pr', {}).get('number')}/reviews":
        if method == "POST":
            fields = [value for value in args[endpoint_at + 1:] if value.startswith("commit_id=")]
            commit = fields[0].partition("=")[2] if fields else ""
            state.setdefault("reviews", []).append({
                "state": "APPROVED", "commit_id": commit,
                "user": {"login": os.environ.get("GH_TOKEN", "fixture-approver").removeprefix("fixture-")},
            })
            write_state(state)
            raise SystemExit(0)
        rows = [
            f"{review['user']['login']} {review['commit_id']}"
            for review in state.get("reviews", []) if review["state"] == "APPROVED"
        ]
        output("\n".join(rows))
        raise SystemExit(0)
    if endpoint.startswith(f"repos/{repo}/statuses/") and method == "POST":
        state.setdefault("statuses", []).append(endpoint.rsplit("/", 1)[-1])
        write_state(state)
        raise SystemExit(0)
    if endpoint == f"repos/{repo}/commits/{state.get('pr', {}).get('headRefOid')}/check-runs?check_name=dod/ready-for-review":
        output({"check_runs": []})
        raise SystemExit(0)

print(f"unexpected fixture gh call: {args!r}", file=sys.stderr)
raise SystemExit(2)
