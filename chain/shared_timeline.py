"""Recover the receipt of an issue or timeline write whose GitHub response was lost."""
import json
import re
import subprocess
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

import github
from shared_publisher import Confirmed, PendingEffect, Unknown, matches_publisher

# What the GitHub command line program prints when no issue was made. A lost answer (a timeout, a 5xx) is not one of these.
REFUSED = re.compile(r"could not add label|has disabled issues|not accessible by|rate.?limit|HTTP 4(?!08)\d\d", re.I)


def _read(path, pages=False, env=None):
    args = ["api", path]
    if pages:
        args.extend(["--paginate", "--slurp"])
    data = json.loads(github.run(args, env=env, check=True).stdout)
    return [row for page in data for row in page] if pages else data


def _arg(args, flags):
    for i, item in enumerate(args[:-1]):
        if item in flags:
            return args[i + 1]
    return None


def _receipt_url(url, details):
    base = r"https://github\.com/" + re.escape(details["repository"])
    suffix = (r"/issues/\d+" if details["action"] == "create" else
              r"/(?:issues|pull)/" + str(details["number"]) + r"#issuecomment-\d+")
    if not isinstance(url, str) or not re.fullmatch(base + suffix, url, re.IGNORECASE):
        return Unknown
    return Confirmed({"returncode": 0, "stdout": url + "\n"})


def observe(details, *, read=_read, env=None):
    base = f"repos/{details['repository']}/issues"
    if details["action"] == "create":
        query = {"state": "all", "per_page": 100}
        if details.get("login"):
            query["creator"] = details["login"]
        path = base + "?" + urlencode(query)
    else:
        path = f"{base}/{details['number']}/comments?per_page=100"
    matches = []
    for row in read(path, pages=True, env=env):
        if "pull_request" in row or not (row.get("body") or "").rstrip().endswith("\n" + details["marker"]):
            continue
        if matches_publisher(row, details):
            matches.append(row)
    return _receipt_url(matches[0]["html_url"], details) if matches else Unknown


def publish(publisher, args, send, *, repo, operation_id, app_slug=None, env=None, read=_read):
    group, action = args[1:3]
    if (group, action) not in (("issue", "create"), ("issue", "comment"), ("pr", "comment")):
        raise ValueError("unsupported timeline command")
    target = _arg(args, {"-R", "--repo"})
    if not target or target.casefold() != repo.casefold():
        raise ValueError("timeline operation must target the owned repository")
    number = None
    if action == "comment":
        if not re.fullmatch(r"[1-9][0-9]*", args[3]):
            raise ValueError("timeline comment requires an issue or PR number")
        number = int(args[3])
    # Prepare the body before reserving remote intent. An unreadable file or
    # missing credential has no remote effect and can be retried immediately.
    argv, contents = list(args), []
    for flag in ("--body", "-b", "--body-file", "-F"):
        if flag in argv:
            index = argv.index(flag)
            body = argv[index + 1]
            if flag in ("--body-file", "-F"):
                if body == "-":
                    raise ValueError("a shared publication requires a replayable body")
                body = Path(body).read_text()
            contents.append(body)
            del argv[index:index + 2]
    if len(contents) != 1:
        raise ValueError("a shared comment or issue requires one explicit body")
    body = contents[0]
    digest = sha256(json.dumps([repo, group, action, number, operation_id, body]).encode()).hexdigest()
    details = {"repository": repo, "action": action, "number": number, "body": body,
               "marker": f"<!-- pr-chain-publication:{digest} -->"}
    if app_slug:
        details["app_slug"] = app_slug
    else:
        details["login"] = read("user", env=env)["login"]

    refusal = []

    def dispatch():
        with TemporaryDirectory(prefix="pr-chain-timeline-") as directory:
            path = Path(directory) / "body.md"
            path.write_text(body.rstrip() + "\n\n" + details["marker"] + "\n")
            proc = send([*argv, "--body-file", str(path)])
        if action == "create" and proc.returncode and REFUSED.search(proc.stderr or ""):
            refusal.append(proc.stderr.strip())
            return {"returncode": proc.returncode, "stdout": ""}  # settled: nothing is left to look for (#1023)
        receipt = _receipt_url((proc.stdout or "").strip(), details)
        if proc.returncode or not isinstance(receipt, Confirmed):
            raise PendingEffect("GitHub timeline receipt requires reconciliation")
        return receipt.value

    result = publisher.perform(operation_id, "github-timeline", details, dispatch,
                               lambda d: observe(d, read=read, env=env))
    why = "".join(refusal) or "GitHub refused this issue before" if result["returncode"] else ""
    return subprocess.CompletedProcess(args, result["returncode"], result["stdout"], why)
