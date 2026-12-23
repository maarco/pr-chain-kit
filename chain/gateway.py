"""GitHub for agents (#744, spec docs/specs/github-gateway/SPEC.md).

One service per host listens on a Unix socket that only its owner can open. It runs as the operator, so `gh` finds the token;
an agent sends the name of a call and its arguments and gets an answer, never the token. Every call goes through
chain/github.py, so it waits in the host's one line like the kit's own calls, and counts under the agent's name.

CALLS is the whole list of what an agent can do. Everything else is refused. The rules are checked here and not in the MCP
server (gateway_mcp.py), because an agent can talk to the socket without it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import select
import shlex
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import NamedTuple

import config
import gh_line
import github

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / "chain" / "gateway-requirements.txt"
START, INSTALL = "pr-chain gateway start", "pr-chain gateway install"
DOWN = f"The GitHub gateway is not running, so nothing was sent to GitHub. A person starts it with: {START}"
AGENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")
MOST_BYTES = 1 << 20  # of one request; the longest comment GitHub takes has 65,536 characters
AT_ONCE = 32  # requests carried out at once; the next ones wait, so many agents cannot crowd the line's file
SECONDS_TO_ASK = 10  # for a request to arrive once its connection is open
SECONDS_TO_START = 30
SECONDS_TO_END = 10  # for calls that are out when the service is told to stop
MOST_LOG = 5_000_000  # bytes; a longer log is put aside at the next start


class Refused(Exception):
    """The call is not carried out. The agent reads this text: it says why, and what to do instead."""


# ---------- what an agent can do ----------

class Call(NamedTuple):
    run: object  # (client, args) -> what the agent gets; a write also gets gone(), whether the agent has hung up
    about: str
    args: dict  # name: JSON schema. The MCP client shows it and the service checks against it
    writes: bool = False


class Served(NamedTuple):
    repos: tuple  # the project's own one first
    labels: tuple  # the ones an agent may set


NUMBER = {"type": "integer", "minimum": 1, "maximum": 10 ** 9, "description": "the number of the issue or pull request"}
LIMIT = {"type": "integer", "minimum": 1, "maximum": 100, "default": 30, "description": "how many at most, the newest"}
STATE = {"type": "string", "enum": ["open", "closed", "all"], "default": "open", "description": "which ones"}
BODY = {"type": "string", "maxLength": 65000, "description": "the text, in Markdown"}
LABEL = {"type": "string", "maxLength": 50, "description": "the label's exact name; a refusal lists the allowed ones"}
REPO = {"type": "string", "maxLength": 140, "description": "owner/name; leave it out for the project's own repository"}


def _login(row):
    return (row.get("user") or {}).get("login")


def _issue(row):
    return {"number": row["number"], "kind": "pull request" if "pull_request" in row else "issue",
            "title": row.get("title") or "", "state": row.get("state"), "state_reason": row.get("state_reason"),
            "author": _login(row), "labels": [label.get("name") for label in row.get("labels") or []],
            "assignees": [person.get("login") for person in row.get("assignees") or []], "comments": row.get("comments"),
            "created_at": row.get("created_at"), "updated_at": row.get("updated_at"), "closed_at": row.get("closed_at"),
            "body": row.get("body") or ""}


def _comment_rows(rows):
    return [{"id": row.get("id"), "author": _login(row), "created_at": row.get("created_at"), "body": row.get("body") or "",
             **({"path": row["path"], "line": row.get("line")} if "path" in row else {})} for row in rows]


def _read_issue(client, a):
    return client.get(f"repos/{client.repo}/issues/{a['number']}", max_age=0, project=_issue)


def _comments(client, a, kind="issues"):
    rows = client.get_pages(f"repos/{client.repo}/{kind}/{a['number']}/comments?per_page=100", 30, max_age=0, project=_comment_rows)
    return {"total": len(rows), "comments": rows[-a["limit"]:]}


def _pull_requests(client, a):
    return [{k: v for k, v in pr.items() if k != "body"} for pr in client.prs(a["state"], limit=a["limit"])]


def _checks(client, a):
    head = client.pr(a["number"], max_age=0)["headRefOid"]
    return {"head": head, "checks": client.checks(head)}


def _changed_files(client, a):
    return client.files(a["number"], client.pr(a["number"], max_age=0)["headRefOid"])


NOTE = "<!-- agent-note -->"  # chain_wrote() in bin/pr-chain: a comment with this is never taken for a person's word
ORDERS = re.compile(r"<!--\s*pr-chain|@dependabot\b", re.IGNORECASE)


def _post(client, path, body, gone):
    """One write. What the agent wrote goes to gh's standard input as JSON, so it can never become a flag, a path or the
    name of a file to read."""
    p = github.run(["api", "-X", "POST", f"repos/{client.repo}/{path}", "--input", "-"], input=json.dumps(body), timeout=60,
                   check=True, answered=gone)
    if p is None:
        raise Refused("The agent hung up while its call was in line, so nothing was sent.")
    return json.loads(p.stdout)


def _add_comment(client, a, gone):
    if ORDERS.search(a["body"]):
        raise Refused("Refused: a comment may not hold the chain's own marks (<!-- pr-chain) or orders to a bot (@dependabot). "
                      "Say it in plain words.")
    posted = _post(client, f"issues/{a['number']}/comments", {"body": f"{NOTE}\n{github.scrub(a['body'])}"}, gone)
    return {"id": posted.get("id"), "url": posted.get("html_url")}


def _add_label(client, a, gone):
    return {"labels": [label.get("name") for label in _post(client, f"issues/{a['number']}/labels", {"labels": [a["label"]]}, gone)]}


CALLS = {
    "list_issues": Call(lambda client, a: client.issues(a["state"], limit=a["limit"]),
                        "The project's issues, without their text.", {"state": STATE, "limit": LIMIT}),
    "read_issue": Call(_read_issue, "One issue with its text, labels and state.", {"number": NUMBER}),
    "read_comments": Call(_comments, "The conversation on an issue or pull request, oldest first.", {"number": NUMBER, "limit": LIMIT}),
    "list_pull_requests": Call(_pull_requests, "The project's pull requests, without their text.", {"state": STATE, "limit": LIMIT}),
    "read_pull_request": Call(lambda client, a: client.pr(a["number"], max_age=0),
                              "One pull request with its text, labels, branch and merge state.", {"number": NUMBER}),
    "read_review_comments": Call(lambda client, a: _comments(client, a, "pulls"),
                                 "The comments on lines of a pull request's change, oldest first.", {"number": NUMBER, "limit": LIMIT}),
    "read_checks": Call(_checks, "The checks on the newest commit of a pull request.", {"number": NUMBER}),
    "read_changed_files": Call(_changed_files, "The files a pull request changes, with the lines added and deleted.",
                               {"number": NUMBER}),
    "add_comment": Call(_add_comment, "Write a comment on an issue or pull request. It is marked as an agent's note.",
                        {"number": NUMBER, "body": BODY}, writes=True),
    "add_label": Call(_add_label, "Set a label on an issue or pull request, one of those the settings allow.",
                      {"number": NUMBER, "label": LABEL}, writes=True),
}


# Why something an agent may well try is not on the list: the first pattern that fits the call's name decides.
WHY_NOT = tuple((re.compile(pattern), why) for pattern, why in (
    ("merge", "The chain merges a pull request itself, after its review, checks and approval."),
    ("approv|review|dismiss", "An approval has to come from the chain's own review or from a person."),
    ("close|open", "When to close or reopen something is decided by a person or the chain."),
    ("delete|remove", "Nothing can be deleted or taken away through the gateway."),
    ("push|commit|branch|file|fork", "Code goes through git: commit it in your worktree; the chain or a person pushes it."),
    ("secret|variable", "Only a person sets secrets, on GitHub."),
    ("workflow|action|job|run", "Only a person starts or changes workflows, on GitHub."),
    ("release|tag", "Only a person or the release job makes releases."),
    ("setting|collaborator|permission|protection|ruleset|hook|key|member|team", "Only a person changes a repository's settings, on GitHub."),
))
WAY_ON = "If it is needed, say so and why in a comment (add_comment)."


def why_not(name):
    """The refusal of a call that is not on the list."""
    known = isinstance(name, str) and next((why for pattern, why in WHY_NOT if pattern.search(name.lower()[:200])), None)
    return f"Refused. {known} {WAY_ON}" if known else \
        f"Refused: {str(name)[:40]!r} is not on the list of what an agent can do here: {', '.join(CALLS)}. {WAY_ON}"


def _fits(value, rule):
    if rule["type"] == "integer":
        return type(value) is int and rule["minimum"] <= value <= rule["maximum"]
    return isinstance(value, str) and (value in rule["enum"] if "enum" in rule else bool(value.strip()) and len(value) <= rule["maxLength"])


def _in_words(rule):
    if rule["type"] == "integer":
        return f"a whole number from {rule['minimum']} to {rule['maximum']}"
    return f"one of {', '.join(rule['enum'])}" if "enum" in rule else f"a text of 1 to {rule['maxLength']} characters"


def checked(name, call, given, served):
    """(repository, arguments) of a call, each one held against its rule: an agent may send anything. null is left out."""
    if not isinstance(given, dict):
        raise Refused(f"{name}: the arguments must be an object.")
    given, args = {arg: value for arg, value in given.items() if value is not None}, {}
    if unknown := [arg for arg in given if arg not in call.args and arg != "repo"]:
        raise Refused(f"{name} has no argument {unknown[0][:40]!r}. It takes: {', '.join([*call.args, 'repo'])}.")
    asked = given.get("repo", served.repos[0])
    repo = next((r for r in served.repos if isinstance(asked, str) and r.lower() == asked.lower()), None)
    if repo is None:
        raise Refused(f"Refused: {str(asked)[:140]!r} is not a repository of this gateway. It serves {', '.join(served.repos)}. "
                      "A person adds one with `repos` under [gateway] in the settings.")
    for arg, rule in call.args.items():
        args[arg] = given.get(arg, rule.get("default"))
        if not _fits(args[arg], rule):
            raise Refused(f"{name}: {arg} must be {_in_words(rule)}.")
    if "label" in args and args["label"] not in served.labels:
        raise Refused(f"Refused: an agent may not set the label {args['label']!r} here. It may set: "
                      f"{', '.join(served.labels) or 'none'}. A person allows one with `labels` under [gateway] in the settings.")
    return repo, args


def schema(call):
    """The arguments of a call as the JSON schema an MCP client reads."""
    args = {**call.args, "repo": REPO}
    return {"type": "object", "properties": args, "additionalProperties": False,
            "required": [name for name, rule in call.args.items() if "default" not in rule]}


def carry_out(request, served, gone):
    """What the agent gets for one request. Raises Refused, or what chain/github.py raises."""
    agent, name = request.get("agent"), request.get("tool")
    if not isinstance(agent, str) or not AGENT.fullmatch(agent):
        raise Refused("An agent's name has 1 to 40 letters, digits, dots, dashes or underscores. Set it in the MCP configuration.")
    call = CALLS.get(name) if isinstance(name, str) else None
    if call is None:
        raise Refused(why_not(name))
    repo, args = checked(name, call, request.get("args"), served)
    only = request.get("only")
    if call.writes and only is not None and (type(only) is not int or only != args["number"]):
        raise Refused(f"Refused: this agent may write only to #{str(only)[:20]}, the one its MCP configuration names. Write it there.")
    with github.on_behalf_of(agent, name):
        client = github.Client(repo, config.CFG.work)
        return call.run(client, args, gone) if call.writes else call.run(client, args)


# ---------- the service ----------

def log(text):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), github.without_token(github.scrub(text)), flush=True)


class _Handler(socketserver.StreamRequestHandler):
    timeout = SECONDS_TO_ASK

    def handle(self):
        line = self.rfile.readline(MOST_BYTES + 1)
        if not line:
            return
        began, request = time.monotonic(), None
        with suppress(ValueError, RecursionError):
            request = json.loads(line)
        if not isinstance(request, dict):
            request, answer, end = {}, {"error": "The request is not one JSON object on one line of at most 1 MB."}, "not a request"
        elif request.get("service") == "status":
            return self.reply(self.server.about())
        else:
            with self.server.at_work():
                answer, end = ({}, "the agent hung up") if self.gone() else self.answer(request)
        log(f"agent {str(request.get('agent'))[:40]!r} {str(request.get('tool'))[:40]!r}: {end}, {time.monotonic() - began:.1f} s")
        self.reply(answer)

    def reply(self, answer):
        """The one way out of the service, so the token is taken out here."""
        self.wfile.write(github.without_token(json.dumps(answer)).encode() + b"\n")

    def gone(self):
        """Whether the agent has hung up. Nobody would hear of a write that is still in line then, so it is not sent."""
        try:
            return bool(select.select([self.connection], [], [], 0)[0]) and not self.connection.recv(1, socket.MSG_PEEK)
        except OSError:
            return True

    def answer(self, request):
        """(what the agent gets, what the log says)."""
        look = " It may have been carried out all the same: read the issue before you send it again." \
            if request.get("tool") in ("add_comment", "add_label") else ""
        try:
            return {"result": carry_out(request, self.server.served, self.gone)}, "done"
        except Refused as no:
            return {"error": str(no)}, "refused"
        except github.Limited as lim:
            return {"error": f"The call waited in line, but its turn did not come. {lim}. GitHub did not carry it out: "
                             "ask again after that time."}, "GitHub's limit"
        except github.NotFound:
            return {"error": "GitHub has no such issue or pull request in this repository."}, "not found"
        except github.GitHubError as exc:
            text = re.sub(r"\S*/gh(?=[: ])", "gh", str(exc))  # where the program lies is nothing for an agent
            known = isinstance(exc, github.NotCarriedOut) or re.search(r"\(HTTP 4\d\d\)", text)  # GitHub refused it, or never got it
            return {"error": text if known else text + look}, "GitHub error"
        except Exception as exc:  # noqa: BLE001 - one call that fails must not take the others down
            return {"error": "The gateway failed on this call. A person finds the reason in its log." + look}, f"failed: {exc!r}"


class Service(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, sock, served):
        self.served, self.since, self.busy = served, time.time(), 0
        self.lock, self.slots = threading.Lock(), threading.BoundedSemaphore(AT_ONCE)
        sock.unlink(missing_ok=True)  # left by a service that was killed; this one holds the lock
        old = os.umask(0o177)  # private from its first moment
        try:
            super().__init__(str(sock), _Handler)
        finally:
            os.umask(old)

    @contextmanager
    def at_work(self):
        """One request at work: counted from its arrival, carried out when one of the slots is free."""
        with self.lock:
            self.busy += 1
        try:
            with self.slots:
                yield
        finally:
            with self.lock:
                self.busy -= 1

    def about(self):
        return {"pid": os.getpid(), "since": self.since, "busy": self.busy, "kit": str(ROOT), **self.served._asdict()}

    def handle_error(self, request, client_address):
        log(f"a connection ended early: {type(sys.exception()).__name__}")


def _make_private(folder):
    """The service's own folder. Who can open the socket can use the token, so nobody else may look in."""
    github.private_dir(github.private_dir(folder.parent) / folder.name)
    info = folder.lstat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise SystemExit(f"pr-chain gateway: {folder} must belong to you and be closed to everyone else")


def _served():
    """What the service answers for. Ends with the reason when it could not work."""
    cfg = config.ensure_standalone()
    if not cfg.gateway_repos:
        raise SystemExit("pr-chain gateway: no repository is configured; set slug under [repo] in the settings")
    if github.login_for() == "anonymous":
        raise SystemExit("pr-chain gateway: gh has no token here; run: gh auth login")
    if cfg.human_label in cfg.gateway_labels:
        raise SystemExit(f"pr-chain gateway: the label {cfg.human_label} is a person's approval, so no agent may set it; take it out "
                         "of labels under [gateway] in the settings")
    return Served(cfg.gateway_repos, cfg.gateway_labels)


def running(folder):
    """The process number of the service, or None. The service holds the lock as long as it lives."""
    if not (folder / "lock").exists():
        return None
    try:
        with github._locked(folder / "lock", most=0):
            return None
    except TimeoutError:
        with suppress(OSError, ValueError):
            return int((folder / "pid").read_text())
        return 0  # it is just starting


def run(folder):
    """The service itself, until it is told to stop."""
    served = _served()
    _make_private(folder)
    try:
        with github._locked(folder / "lock", most=2):
            (folder / "pid").write_text(str(os.getpid()))
            try:
                server = Service(folder / "sock", served)
            except OSError as exc:
                raise SystemExit(f"pr-chain gateway: no socket at {folder / 'sock'}: {exc}. A shorter path: PR_CHAIN_STATE_DIR") from exc
            for sign in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sign, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
            log(f"started for {', '.join(served.repos)}")
            server.serve_forever(poll_interval=0.1)
            server.server_close()
            (folder / "sock").unlink(missing_ok=True)
            end = time.monotonic() + SECONDS_TO_END  # a call that is out gets its answer; one that is in line is dropped
            while server.busy and time.monotonic() < end:
                time.sleep(0.05)
            log("stopped")
    except TimeoutError:
        raise SystemExit("pr-chain gateway: it is already running") from None


# ---------- the commands ----------

def ask(sock, request, timeout):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(timeout)
        s.connect(str(sock))
        s.sendall(json.dumps(request).encode() + b"\n")
        return json.loads(s.makefile("rb").readline())


def start(folder):
    if (pid := running(folder)) is not None:
        print(f"the gateway is already running (pid {pid})")
        return 0
    _served()  # what is wrong with the settings is said here, not in the log
    _make_private(folder)
    if (folder / "log").exists() and (folder / "log").stat().st_size > MOST_LOG:
        os.replace(folder / "log", folder / "log.old")
    with open(folder / "log", "a", opener=lambda path, flags: os.open(path, flags, 0o600)) as out:
        service = subprocess.Popen([sys.executable, "-B", str(ROOT / "bin" / "pr-chain-gateway"), "run"],
                                   stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
    end = time.monotonic() + SECONDS_TO_START
    while time.monotonic() < end and service.poll() is None:
        with suppress(OSError, ValueError):
            ask(folder / "sock", {"service": "status"}, 5)
            return status(folder)
        time.sleep(0.05)
    service.kill()
    raise SystemExit(f"pr-chain gateway: it did not start. The end of {folder / 'log'}:\n" + (folder / "log").read_text()[-600:])


def status(folder):
    if running(folder) is None:
        print(f"the gateway is not running; start it with: {START}")
        return 1
    try:
        about = ask(folder / "sock", {"service": "status"}, 5)
    except (OSError, ValueError) as exc:
        print(f"the gateway does not answer ({exc}); its log is {folder / 'log'}")
        return 1
    print(f"the gateway runs (pid {about['pid']}) since {time.strftime('%Y-%m-%d %H:%M', time.localtime(about['since']))}, "
          f"{about['busy']} requests at work\nsocket: {folder / 'sock'}\nrepositories: {', '.join(about['repos'])}\n"
          f"labels an agent may set: {', '.join(about['labels']) or 'none'}")
    if about["kit"] != str(ROOT):
        print(f"it runs another copy of the kit ({about['kit']}); stop and start it")
    if not _installed(folder):
        print(f"agents cannot reach it yet: its MCP server is missing or older than the kit; run: {INSTALL}")
    return 0


def stop(folder):
    end, told = time.monotonic() + SECONDS_TO_END + 5, None
    while (pid := running(folder)) is not None:
        if pid and pid != told:  # 0: it is just starting and says who it is in a moment
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
            told = pid
        if time.monotonic() > end:
            raise SystemExit(f"pr-chain gateway: process {pid} does not stop")
        time.sleep(0.05)
    print("the gateway is stopped")
    return 0


def _installed(folder):
    with suppress(OSError):
        return (folder / "venv" / "bin" / "python").exists() and (folder / "installed").read_text() == REQUIREMENTS.read_text()
    return False


def _drop(env):
    if env.is_symlink():
        env.unlink()
    else:
        shutil.rmtree(env, ignore_errors=True)


def _agent_lines(folder):
    """What an agent's MCP configuration needs. The `pr-chain` on PATH still fits after an update of the kit; when that one
    is another copy, this Python runs this copy."""
    command, args = sys.executable, ["-B", str(ROOT / "bin" / "pr-chain-gateway")]
    if kit := shutil.which("pr-chain"):
        with suppress(OSError, subprocess.TimeoutExpired):
            if subprocess.run([kit, "path"], capture_output=True, text=True, timeout=30, check=False).stdout.strip() == str(ROOT):
                command, args = os.path.abspath(kit), ["gateway"]
    args += ["mcp", "--agent", "NAME", "--socket", str(folder / "sock")]
    claude = json.dumps({"mcpServers": {"pr-chain-github": {"command": command, "args": args}}}, indent=2)
    return f"""Give each agent a NAME of its own; its calls are counted under it. An agent that works on one pull request also gets
"--only", "<number>" and can then write nowhere else.

Claude Code, in .mcp.json:

{claude}

Codex, in config.toml (its own limit for a call is a minute, but a call can wait in line for longer):

[mcp_servers.pr-chain-github]
command = {json.dumps(command)}
args = {json.dumps(args)}
tool_timeout_sec = {int(gh_line.setting("gh_wait_max_seconds")) + 60}

Then start the service with: {START}"""


# What `install` puts on PATH. It is a shell script, so that gh also works when the kit or its Python is gone.
STARTER = """#!/bin/sh
# pr-chain gh stand-in: `pr-chain gateway uninstall` takes it away
kit={kit}
python={python}
cache={cache}
[ -f "$kit" ] && [ -x "$python" ] && exec "$python" -IS -X pycache_prefix="$cache" "$kit" "$@"
set -f
IFS=:
for folder in $PATH; do
  gh=${{folder:-.}}/gh
  [ -f "$gh" ] && [ -x "$gh" ] || continue
  {{ read -r second; read -r second; }} <"$gh" 2>/dev/null
  case $second in "# pr-chain gh stand-in"*) continue ;; esac
  echo "gh: pr-chain does not count this call: the kit or its Python has moved; run: pr-chain gateway install" >&2
  exec "$gh" "$@"
done
echo "gh: command not found (there is only the stand-in of pr-chain on PATH)" >&2
exit 127
"""


def _stand_in(folder):
    """Where the `gh` stand-in lies: a folder with nothing else in it, because it goes on PATH."""
    return folder.parent / "bin" / "gh"


def _put_stand_in(gh, cache):
    kit = ROOT
    if ROOT.parent.name == "releases" and (current := ROOT.parents[1] / "current").resolve() == ROOT:
        kit = current  # a managed installation: this path still fits after an update
    github.private_dir(gh.parent)
    new = gh.with_name(".gh.new")
    new.write_text(STARTER.format(kit=shlex.quote(str(kit / "bin" / "gh-stand-in")), python=shlex.quote(sys.executable),
                                  cache=shlex.quote(str(cache))))
    new.chmod(0o755)
    os.replace(new, gh)
    print(f"""
For the gh commands that people, scripts and skills start: put this line at the end of your shell's start file, and into scheduled
jobs. A gh then waits its turn in the same line as the kit's calls.

export PATH={shlex.quote(str(gh.parent))}:"$PATH\"""")


def install(folder):
    """Make the MCP server's own environment, once per set of packages, print what an agent needs, and put the `gh` stand-in
    in its place (#743)."""
    gh = _stand_in(folder)
    if os.path.lexists(gh) and not config.is_stand_in(gh):
        raise SystemExit(f"pr-chain gateway: {gh} is not the kit's, so nothing was changed; move it away first")
    _make_private(folder)
    env, python = folder / "venv", str(folder / "venv" / "bin" / "python")
    if not _installed(folder):
        (folder / "installed").unlink(missing_ok=True)
        _drop(env)
        print("making the environment of the MCP server ...", flush=True)
        for argv in ([sys.executable, "-m", "venv", str(env)],
                     # ready-made packages of exactly these versions: no other one, and no package's own code runs here
                     [python, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-deps", "--only-binary", ":all:",
                      "-r", str(REQUIREMENTS)],
                     [python, "-c", "import mcp.server.lowlevel, mcp.server.stdio"]):
            p = subprocess.run(argv, env=config.child_env(), capture_output=True, text=True, check=False)
            if p.returncode:
                _drop(env)
                raise SystemExit("pr-chain gateway: the environment could not be made, and nothing else has changed:\n"
                                 + github.scrub(p.stderr or p.stdout)[-1500:])
        (folder / "installed").write_text(REQUIREMENTS.read_text())
    print(_agent_lines(folder))
    _put_stand_in(gh, folder / "pycache")  # without a cache a call starts three times slower; the kit's own folder stays clean
    return 0


def uninstall(folder):
    stop(folder)
    if folder.exists():
        shutil.rmtree(folder)
    gh = _stand_in(folder)
    if config.is_stand_in(gh):
        gh.unlink()
        with suppress(OSError):  # something else lies there too
            gh.parent.rmdir()
    print("the gateway is removed; take its lines out of your agents' MCP configuration too, and its folder out of PATH")
    return 0


def mcp(sock, agent, only):
    """Become the MCP server, which runs in the gateway's own environment. Reads no configuration: an agent has none."""
    python = Path(sock).parent / "venv" / "bin" / "python"
    if not python.exists():
        raise SystemExit("pr-chain gateway: its environment is missing; a person makes it with: " + INSTALL)
    os.execv(python, [str(python), "-B", str(ROOT / "chain" / "gateway_mcp.py"), "--agent", agent, "--socket", str(sock),
                      *(["--only", str(only)] if only else [])])


def main(argv):
    ap = argparse.ArgumentParser(prog="pr-chain gateway", description="GitHub for agents: one service that holds the token, "
                                                                      "and an MCP server that hands an agent's calls to it")
    sub = ap.add_subparsers(dest="cmd", required=True)
    commands = {"install": install, "start": start, "status": status, "stop": stop, "uninstall": uninstall, "run": run}
    for name, about in (("install", "make the MCP server's environment and the gh stand-in, and print the lines to add"),
                        ("start", "start the service"), ("status", "say whether it runs and what it serves"),
                        ("stop", "stop the service"), ("uninstall", "stop the service and remove all it made"),
                        ("run", "run the service in this terminal")):
        sub.add_parser(name, help=about)
    server = sub.add_parser("mcp", help="the MCP server; an agent's configuration starts it")
    server.add_argument("--agent", required=True, help="the name the agent's calls are counted under")
    server.add_argument("--socket", default=str(github.state_dir() / "gateway" / "sock"))
    server.add_argument("--only", type=int, metavar="NUMBER", help="the one issue or pull request the agent may write to")
    a = ap.parse_args(argv)
    if a.cmd == "mcp":
        return mcp(a.socket, a.agent, a.only)
    return commands[a.cmd](github.state_dir() / "gateway")
