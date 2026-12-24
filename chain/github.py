"""How every pr-chain process talks to GitHub (#353, spec docs/specs/353-github-client.md).

`run()` is the only place the kit starts a `gh` process. It checks a rate-limit guard first and trips it when GitHub answers
with a limit, so one block stops every process on the host that uses the same account. `Client` reads through
conditional REST requests: a 304 answer costs no rate limit, so polling an unchanged repo is free.

gh stays the transport: it owns authentication, hosts and proxies. Tokens are held in memory only; the guard and the
cache are keyed by the account's login, never by the token.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import replace
from pathlib import Path

import gh_line
from atomic import write_json_atomic

EX_LIMITED = 75  # EX_TEMPFAIL: GitHub said stop; try again after the block
CORRUPT_BLOCK = 60
LOW_WATER = 0.10
RESOURCES = ("core", "graphql")

LIMIT_RE = re.compile(r"API rate limit|rate limit (?:already )?exceeded|secondary rate limit|abuse detection|"
                      r"GitHub rate limit: paused", re.IGNORECASE)
TOKEN_SHAPE = r"\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"
SECRET_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----|" + TOKEN_SHAPE +
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|(?i:aws_secret_access_key|secret_access_key|aws_secret)\s*[=:]\s*\S+"
    r"|\bsk-(?:ant-)?[A-Za-z0-9_-]{16,}|\bxox[abposr]-[A-Za-z0-9-]{10,}|(?i:bearer)\s+[A-Za-z0-9._~+/=-]{16,}"
    r"|\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|\bnpm_[A-Za-z0-9]{30,}|\bglpat-[A-Za-z0-9_-]{20,}"
    r"|(?i:\b[\w.-]*(?:api_?key|token|secret|password|passwd)[\w.-]*\s*[=:]\s*)[\"']?[^\s\"']{8,}",
    re.DOTALL)


def scrub(text) -> str:
    """text with every secret shape replaced: for anything written to disk or put in an error message."""
    return SECRET_RE.sub("[redacted]", text or "")


class GitHubError(RuntimeError):
    """A gh call that failed for a reason other than a rate limit. A RuntimeError, so existing handlers still apply."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class NotFound(GitHubError):
    pass


class NotCarriedOut(GitHubError):
    """The gateway cannot keep its records, and GitHub did not carry out the call: it was not sent, or it was refused (#731)."""


def _unusable(what, why):
    """The gateway cannot keep its records, so the call stops here: it never goes out uncounted and never waits for a
    pause nobody asked for (#731). The folder stays out of the message, which can end up in a comment."""
    return NotCarriedOut("the call was not sent: the GitHub gateway cannot keep its records "
                         f"({what}: {getattr(why, 'strerror', None) or why})")


def _save(what, save, *args):
    """Save a record of a call that is over. Its answer counts more than the record: a failure is told, never raised."""
    try:
        save(*args)
    except (sqlite3.Error, OSError) as exc:
        with suppress(OSError, ValueError):  # the disk that is full may hold this program's log too
            print(f"GitHub gateway: {what} could not be saved: {exc}", file=sys.stderr)


class Limited(BaseException):
    """GitHub said stop. A BaseException, like SystemExit, so the chain's many `except Exception` handlers cannot turn
    a limit into "nothing found". Catch it by name only where a process decides what to do next."""

    def __init__(self, resource, until, kind="secondary", reason=""):
        super().__init__(f"GitHub rate limit: paused until {_clock(until)} ({resource}, {kind})")
        self.resource, self.until, self.kind, self.reason = resource, until, kind, reason

    def result(self):
        return f"LIMITED until={int(self.until)}"


def _clock(epoch):
    return time.strftime("%H:%M:%S", time.localtime(epoch))


# ---------- where things live ----------

def state_dir() -> Path:
    """Host-wide folder for guard files, shared by every repo and board: PR_CHAIN_STATE_DIR, else XDG state."""
    base = os.environ.get("PR_CHAIN_STATE_DIR") or os.path.join(
        os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "pr-chain")
    return Path(base)


def private_dir(path) -> Path:
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _safe(name) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(name))[:120]


# ---------- spawning gh ----------

def gh_bin() -> str:
    try:
        import config  # the chain's one resolver: [tools] gh, then PATH, then the old paths
        return config.gh_bin()
    except (ImportError, OSError, ValueError, KeyError, RuntimeError):  # config needs PR_CHAIN_CONFIG
        return shutil.which("gh") or "gh"


def _default_spawn(argv, env=None, cwd=None, timeout=300, input=None):
    try:
        lock_fd = child_lock_fd()
        inherited = {"pass_fds": (lock_fd,)} if lock_fd is not None else {}
        with subprocess.Popen(argv, env=env, cwd=cwd, stdin=None if input is None else subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **inherited) as child:
            try:
                child_started(child.pid)
                out, err = child.communicate(input, timeout=timeout)
            except BaseException:
                child.kill()
                raise
        return subprocess.CompletedProcess(argv, child.returncode, out, err)
    except FileNotFoundError:
        return subprocess.CompletedProcess(argv, 127, "", f"{argv[0]}: command not found")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", f"{' '.join(map(str, argv[:5]))}: timed out after {timeout} s")


_SPAWN = [_default_spawn]


def set_spawn(fn):
    """Install the process runner every gh start uses (bin/pr-chain installs its process-group-aware one; tests a stub).
    fn(argv, env=None, cwd=None, timeout=300, input=None) -> CompletedProcess. It passes child_lock_fd() to the child before
    calling child_started(pid) once gh runs."""
    _SPAWN[0] = fn or _default_spawn


def _merged_env(env):
    return dict(os.environ) if env is None else dict(env)


# ---------- identity: the account behind a command's token ----------

_LOGIN_MEMO: dict[str, str] = {}


def _token(env) -> str:
    e = _merged_env(env)
    tok = e.get("GH_TOKEN") or e.get("GITHUB_TOKEN")
    if tok:
        return tok
    memo = "active:" + e.get("GH_CONFIG_DIR", "") + ":" + e.get("GH_HOST", "")
    if memo not in _LOGIN_MEMO:
        p = _SPAWN[0]([gh_bin(), "auth", "token"], env=e, timeout=20)
        _LOGIN_MEMO[memo] = (p.stdout or "").strip() if p.returncode == 0 else ""
    return _LOGIN_MEMO[memo]


def without_token(text, env=None) -> str:
    """text without the token a command would use, whatever that looks like, and without anything shaped like a GitHub token.
    Unlike scrub() it leaves the rest of a text as it is, so it fits what GitHub answered too (#744)."""
    tok = _token(env)
    return re.sub(TOKEN_SHAPE, "[redacted]", text.replace(tok, "[redacted]") if tok else text)


def login_for(env=None) -> str:
    """The login of the account a command would act as. Read once per token with `gh api user` and remembered on disk
    as sha256(token)[:16] -> login; the token itself is never stored."""
    tok = _token(env)
    if not tok:
        return "anonymous"
    key = hashlib.sha256(tok.encode()).hexdigest()[:16]
    if key in _LOGIN_MEMO:
        return _LOGIN_MEMO[key]
    book = private_dir(state_dir()) / "logins.json"
    try:
        known = json.loads(book.read_text())
    except (OSError, ValueError):
        known = {}
    if key in known:
        _LOGIN_MEMO[key] = known[key]
        return known[key]
    e = _merged_env(env)
    e["GH_TOKEN"] = tok
    # We need this answer to name the account's line. Until then, queue it on a stable line keyed by this token.
    p = run(["api", "user", "--jq", ".login"], env=e, timeout=30, _login="token-" + key)
    login = (p.stdout or "").strip()
    if p.returncode or not re.fullmatch(r"[A-Za-z0-9-]+(\[bot\])?", login):
        _LOGIN_MEMO[key] = "token-" + key  # stable for this token; looked up again by the next process, not every call
        return _LOGIN_MEMO[key]
    with _locked(state_dir() / ".logins.lock"):
        try:
            known = json.loads(book.read_text())
        except (OSError, ValueError):
            known = {}
        known[key] = login
        write_json_atomic(book, known)
    _LOGIN_MEMO[key] = login
    return login


# ---------- the guard ----------

@contextmanager
def _locked(path, most=None, needed=True):
    """Hold the lock file `path`, after waiting `most` seconds for it (stock gh_lock_seconds). Then a needed lock raises
    TimeoutError; a lock that only saves work is done without. No caller waits forever for a process that hangs (#731)."""
    private_dir(Path(path).parent)
    with open(path, "a") as fh:
        os.chmod(path, 0o600)
        end = time.monotonic() + (gh_line.setting("gh_lock_seconds") if most is None else most)
        locked = False
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    if needed:
                        raise TimeoutError(f"{Path(path).name} is held by another process") from None
                    break
            time.sleep(gh_line.setting("gh_poll_seconds") / 10)
        try:
            yield locked
        finally:
            if locked:
                fcntl.flock(fh, fcntl.LOCK_UN)


class Guard:
    """Rate-limit state for one account, one file per resource, shared by every process on the host."""

    def __init__(self, login, root=None):
        self.login = login
        self.root = Path(root) if root else state_dir() / "gh-limit"

    def _path(self, resource):
        return self.root / f"{_safe(self.login)}.{resource}.json"

    def _read(self, resource):
        path = self._path(resource)
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):  # corrupt: block briefly and say so; never block forever
            now = time.time()
            data = {"blocked_until": now + CORRUPT_BLOCK, "kind": "secondary", "reason": "guard file unreadable",
                    "strikes": 0}
            try:
                private_dir(self.root)
                write_json_atomic(path, data)
            except OSError as exc:  # no pause: it would start anew on every read and never end. check() stops the call
                return {"unusable": exc.strerror or str(exc)}
            return data

    def _update(self, resource, fn):
        if self.root.parent == state_dir():
            private_dir(self.root.parent)
        with _locked(self.root / ".lock"):
            data = self._read(resource)
            now = time.time()
            hour = int(now // 3600)
            if data.get("hour") != hour:
                data["prev"] = {k: data.get(k, 0) for k in ("requests", "not_modified", "limited")}
                data["prev"]["callers"] = data.get("callers", {})
                data.update(hour=hour, requests=0, not_modified=0, limited=0, callers={})
            fn(data, now)
            write_json_atomic(self._path(resource), data)
            return data

    def check(self, resource=None):
        """Raise Limited while `resource` (or, for None, either resource) is blocked, and GitHubError when the guard's
        files cannot be used. Never touches the network."""
        now = time.time()
        for r in (resource,) if resource else RESOURCES:
            d = self._read(r)
            if d.get("unusable"):
                raise _unusable(self._path(r).name, d["unusable"])
            if d.get("blocked_until", 0) > now:
                raise Limited(r, d["blocked_until"], d.get("kind", "secondary"), d.get("reason", ""))

    def observe(self, resource, status=None, headers=None, caller=None):
        """Count one request (and, given `caller`, which program and command made it) and record the budget GitHub
        reported."""
        headers = headers or {}
        resource = headers.get("x-ratelimit-resource") or resource
        if resource not in RESOURCES:
            return

        def f(d, now):
            d["requests"] = d.get("requests", 0) + 1
            if caller:  # #499: the busiest caller on a shared account, readable from the host
                d.setdefault("callers", {})[caller] = d.get("callers", {}).get(caller, 0) + 1
            if status == 304:
                d["not_modified"] = d.get("not_modified", 0) + 1
            for h, k in (("x-ratelimit-remaining", "remaining"), ("x-ratelimit-limit", "limit"),
                         ("x-ratelimit-reset", "reset")):
                if headers.get(h, "").isdigit():
                    d[k] = int(headers[h])
            if status is not None and status < 400 and d.get("blocked_until", 0) <= now:
                d["strikes"] = 0
        self._update(resource, f)

    def record_budget(self, resource, remaining, limit, reset):
        """Budget read from GET /rate_limit (free), so low water works for GraphQL, whose gh calls print no headers."""
        def f(d, now):
            d.update(remaining=int(remaining), limit=int(limit), reset=int(reset), budget_read=now)
        self._update(resource, f)

    def trip(self, resource, kind, until=None, reason=""):
        """Start or extend a block. Never shortens one, and never ends sooner than gh_block_min_seconds from now."""
        out = {}

        def f(d, now):
            fresh = d.get("blocked_until", 0) <= now  # calls refused together are one refusal, not one strike each (#731)
            strikes = d.get("strikes", 0) + (1 if kind == "secondary" and (fresh or not d.get("strikes")) else 0)
            end = until if until is not None else now + min(
                gh_line.setting("gh_block_first_seconds") * 2 ** max(strikes - 1, 0), gh_line.setting("gh_block_max_seconds"))
            end = max(end, now + gh_line.setting("gh_block_min_seconds"), d.get("blocked_until", 0))
            d.update(blocked_until=end, kind=kind, reason=scrub(reason)[-200:], strikes=strikes, tripped=now,
                     limited=d.get("limited", 0) + 1)
            out["until"] = end
        self._update(resource, f)
        return out["until"]

    def low(self, resource):
        """Under LOW_WATER of the resource's budget left (as last seen), before its reset."""
        d = self._read(resource)
        lim, rem = d.get("limit"), d.get("remaining")
        return bool(lim) and rem is not None and rem < LOW_WATER * lim and d.get("reset", 0) > time.time()

    def state(self):
        return {r: self._read(r) for r in RESOURCES}


def guard_for(env=None) -> Guard:
    return Guard(login_for(env))


def accounts() -> dict:
    """Every account with a guard file or a line on this host: {login: {resource: state}} (for status and doctor)."""
    root = state_dir() / "gh-limit"
    out: dict = {}
    for f in sorted(root.glob("*.json")) if root.exists() else []:
        login, _, resource = f.stem.rpartition(".")
        if resource in RESOURCES and login:
            out.setdefault(login, {})[resource] = Guard(login, root)._read(resource)
    for f in sorted(root.glob("*.line.db")):  # an account that only typed calls or the updater use (#743)
        out.setdefault(f.name.removesuffix(".line.db"), {})
    return out


def paused_until(env=None, resources=RESOURCES) -> float:
    """When the latest block on this account's resources ends; 0 when none is active."""
    g, now = guard_for(env), time.time()
    return max([0] + [d.get("blocked_until", 0) for r, d in g.state().items() if r in resources
                      and d.get("blocked_until", 0) > now])


# ---------- which budget a gh command spends ----------

_API_VALUE_FLAGS = {"-X", "--method", "-H", "--header", "-f", "--raw-field", "-F", "--field", "-q", "--jq", "-t",
                    "--template", "--input", "--cache", "-p", "--preview", "--hostname"}


def resource_of(args):
    """'core' for REST, 'graphql' for GraphQL, 'free' for /rate_limit, and None for calls spending either budget."""
    a = [str(x) for x in args]
    if a[:1] == ["api"]:
        if a[:2] == ["api", "rate_limit"]:
            return "free"  # this endpoint is free against primary quotas
        i = 1
        while i < len(a):
            if a[i] in _API_VALUE_FLAGS:
                i += 2
                continue
            if a[i].startswith("-"):
                i += 1
                continue
            return "graphql" if a[i].strip("/") == "graphql" else "core"
        return None
    if len(a) > 1 and a[0] in ("pr", "issue", "repo") and a[1] in ("list", "view", "status") and "--json" in a:
        return "graphql"
    return None


# ---------- run: the one place gh starts ----------

def _parse_include(text):
    """`gh api -i` output -> (status, {header: value}, body)."""
    text = text or ""
    head, sep, body = text.partition("\r\n\r\n")
    if not sep:
        head, sep, body = text.partition("\n\n")
    lines = head.replace("\r\n", "\n").split("\n")
    m = re.match(r"HTTP/[\d.]+\s+(\d{3})", lines[0] if lines else "")
    if not m:
        return None, {}, text
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        if k:
            headers[k.strip().lower()] = v.strip()
    return int(m.group(1)), headers, body


def _limit_answer(status, headers, text):
    return (status in (403, 429) and (headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers
                                      or LIMIT_RE.search(text or ""))) or (status is None and LIMIT_RE.search(text or ""))


def rate_limit(env=None) -> dict:
    """GET /rate_limit in the shared line; record its budgets and its cost-free run time. {} when it cannot be read."""
    e = _merged_env(env)
    elapsed = []
    try:
        g = guard_for(env)
        p = run(["api", "rate_limit"], env=e, timeout=30, _login=g.login, _elapsed=elapsed)
    except (GitHubError, OSError):
        return {}
    try:
        res = json.loads(p.stdout or "")["resources"] if p.returncode == 0 else {}
    except (ValueError, KeyError, TypeError):
        res = {}
    for r in RESOURCES:
        if isinstance(res.get(r), dict) and {"remaining", "limit", "reset"} <= set(res[r]):
            g.record_budget(r, res[r]["remaining"], res[r]["limit"], res[r]["reset"])
    if res and elapsed:
        line = gh_line.Line(g.login, g.root)
        _save("the run time of a free call", line.free, elapsed[-1])
        line.close()
    return res


def trip_from_answer(resource, status, headers, text, env=None, probe=True):
    """A limit answer: block until GitHub's reset (primary), Retry-After, or the secondary schedule. Returns Limited."""
    g, now = guard_for(env), time.time()
    reason = (text or "").strip().splitlines()[-1:] or [""]
    resource = headers.get("x-ratelimit-resource") or resource
    if headers.get("x-ratelimit-remaining") == "0" and headers.get("x-ratelimit-reset", "").isdigit():
        r = resource or "core"
        return Limited(r, g.trip(r, "primary", int(headers["x-ratelimit-reset"]), reason[0]), "primary", reason[0])
    if headers.get("retry-after", "").isdigit():
        targets = [resource] if resource in RESOURCES else list(RESOURCES)
        ends = [g.trip(r, "secondary", now + int(headers["retry-after"]), reason[0]) for r in targets]
        return Limited(targets[0], max(ends), "secondary", reason[0])
    budget = rate_limit(env) if probe else {}  # the rate-limit probe itself cannot recursively probe
    targets = [resource] if resource in RESOURCES else list(RESOURCES)
    out = None
    for r in targets:
        info = budget.get(r) if isinstance(budget.get(r), dict) else {}
        if info.get("remaining") == 0 and info.get("reset"):
            lim = Limited(r, g.trip(r, "primary", int(info["reset"]), reason[0]), "primary", reason[0])
        else:  # budget left but still refused (a secondary limit, or GraphQL reporting a limit /rate_limit hides)
            lim = Limited(r, g.trip(r, "secondary", None, reason[0]), "secondary", reason[0])
        out = lim if out is None or lim.until > out.until else out
    return out


_WAIT = threading.local()
_ACTIVE_CALL = threading.local()


def child_started(pid):
    """Bind a spawned child to its call so an orphan still owns the slot until it exits."""
    active = getattr(_ACTIVE_CALL, "current", None)
    if active:
        line, ticket = active
        _save("the child of a call", line.set_owner, ticket, pid)


def child_lock_fd():
    """The child runner inherits the ticket lock before it starts gh."""
    active = getattr(_ACTIVE_CALL, "current", None)
    if active:
        line, ticket = active
        return line.child_fd(ticket)
    return None


@contextmanager
def wait_at_most(seconds):
    """In this thread, a call hears of a limit after this long: for work that must not be held up (#731)."""
    old = getattr(_WAIT, "most", None)
    _WAIT.most = seconds
    try:
        yield
    finally:
        _WAIT.most = old


@contextmanager
def on_behalf_of(agent, command):
    """In this thread, a call waits in line and shows in `pr-chain status` under the agent that asked for it (#744). The
    prefix keeps the name an agent goes by from ever being one of the kit's programs that go first."""
    old = getattr(_WAIT, "caller", None)
    _WAIT.caller = ("agent:" + agent, command)
    try:
        yield
    finally:
        _WAIT.caller = old


def _caller():
    """(program, command): who asks for the calls of this thread."""
    return getattr(_WAIT, "caller", None) or (os.path.basename(sys.argv[0] or "python"),
                                              next((a for a in sys.argv[1:2] if a.isalpha()), ""))


_MADE = re.compile(r"https://\S+/(?:pull|issues)/\d+")  # a refused command that printed this did its main work already


def _pause(guard, resource, call, deadline):
    """The Limited this call has to wait out, or None. Only a call that may wait also leaves the last part of the hourly
    quota to callers that go before it."""
    if resource != "free":
        try:
            guard.check(resource)
        except Limited as lim:
            return lim
    now = time.time()
    if call.rank != gh_line.FIRST and deadline > now:
        floor = gh_line.setting("gh_normal_quota_floor" if call.rank == gh_line.NORMAL else "gh_background_quota_floor")
        for r in (resource,) if resource else RESOURCES:
            d = guard._read(r)
            if d.get("limit") and d.get("remaining") is not None and d.get("reset", 0) > now \
                    and d["remaining"] < floor * d["limit"]:
                return Limited(r, d["reset"], "primary", "hourly quota nearly used")
    return None


def _turn(guard, resource, call, line, deadline):
    """(ticket, None) when the call may go out now, else (None, the Limited it has to wait out)."""
    try:
        line.open()  # before any wait: a line that cannot be used stops the call at once
        lim = _pause(guard, resource, call, deadline)
        if lim is None:
            ticket = line.take(call, line.clock() + deadline - time.time())
            if ticket is None:
                lim = Limited(resource or "graphql", time.time() + gh_line.setting("gh_minute_seconds"), reason="no room in line")
            else:
                lim = _pause(guard, resource, call, deadline)
                if lim is None:
                    return ticket, None
                line.give_back(ticket)  # GitHub said stop while this call was in line
        return None, lim
    except (sqlite3.Error, OSError) as exc:
        raise _unusable(line.path.name, exc) from exc


def _refusal(resource, status, headers, p, text, env, probe=True):
    """GitHub refused the call: note the block for every process and return it as Limited."""
    try:
        return trip_from_answer(resource, status, headers, text, env, probe=probe)
    except OSError as exc:
        if _MADE.search(p.stdout or ""):  # the caller has to hear what the command made, noted or not
            return Limited(resource or "graphql", time.time() + gh_line.setting("gh_block_min_seconds"), reason=str(exc))
        raise NotCarriedOut(f"GitHub refused the call, and the gateway cannot keep its records ({exc.strerror or exc})") from exc


def _in_line(argv, args, resource, guard, call, line, deadline, env, cwd, timeout, input, answered, elapsed=None):
    """Wait for a turn, start gh, and do both again after a refusal: (process, status, headers, None) for an answer,
    (process or None, None, {}, Limited) when the deadline passes first, (None, None, {}, None) when nothing had to be sent."""
    while True:
        p, (ticket, lim) = None, _turn(guard, resource, call, line, deadline)
        if lim is None:
            answer = answered() if answered else False
            if answer is True:
                _save("a turn that was not used", line.give_back, ticket)
                return None, None, {}, None
            if answer is None:
                _save("a turn that was not used", line.give_back, ticket)
                remaining = deadline - time.time()
                if remaining <= 0:
                    return None, None, {}, Limited(
                        resource or "graphql", time.time() + gh_line.setting("gh_block_min_seconds"),
                        reason="the shared read is still in progress")
                time.sleep(min(gh_line.setting("gh_poll_seconds"), remaining))
                continue
            refused, status, headers = False, None, {}
            previous = getattr(_ACTIVE_CALL, "current", None)
            _ACTIVE_CALL.current = (line, ticket)
            try:
                try:
                    line.set_owner(ticket, -os.getpid())  # unknown child until the process runner reports its pid
                except (sqlite3.Error, OSError) as exc:
                    raise _unusable(line.path.name, exc) from exc
                began = time.monotonic() if elapsed is not None else None
                p = _SPAWN[0](argv, env=env, cwd=cwd, timeout=timeout, input=input)
                if elapsed is not None:
                    elapsed.append(time.monotonic() - began)
                _save("the end of a child call", line.set_owner, ticket, 0)
                status, headers, _ = _parse_include(p.stdout) if "-i" in args or "--include" in args else (None, {}, "")
                text = (p.stderr or "") + "\n" + (p.stdout or "")[-2000:]
                refused = bool(p.returncode and status != 304 and _limit_answer(status, headers, text))
                if not refused:
                    return p, status, headers, None
            finally:  # release the turn before a rate-limit probe takes its own
                _ACTIVE_CALL.current = previous
                _save("the end of a call", line.done, ticket, refused, status, headers)
            lim = _refusal(resource, status, headers, p, text, env, probe=args[:2] != ["api", "rate_limit"])
        if lim.until <= deadline and not (p and _MADE.search(p.stdout or "")):
            time.sleep(max(0.0, min(lim.until - time.time(), gh_line.setting("gh_line_stale_seconds"))))
            continue
        return p, None, {}, lim


def run(args, env=None, cwd=None, check=False, timeout=300, input=None, answered=None, _login=None, _elapsed=None):
    """Run `gh <args>` when its turn comes (#731). The call waits in the host's line for room under GitHub's limits, waits
    out a block, and is sent again when GitHub refuses it. Only when gh_wait_max_seconds pass first does the caller hear
    of a limit: check=True raises Limited, check=False returns a CompletedProcess with return code 75. Other failures:
    check=True raises GitHubError with a scrubbed message. A gateway that cannot keep its records raises GitHubError
    before the call; after it, the answer is returned all the same. answered() is asked when the turn comes: true means
    another process has the answer, while None means it is still sending the same read and this turn should be released."""
    argv = [gh_bin(), *map(str, args)]
    resource = resource_of(args)
    try:
        guard = Guard(_login) if _login is not None else guard_for(env)
    except OSError as exc:
        raise _unusable("the name of the account", exc) from exc
    program, command = _caller()
    call = gh_line.describe(args, resource, program, command, timeout or gh_line.setting("gh_wait_max_seconds"))
    patience, most = gh_line.patience(program), getattr(_WAIT, "most", None)
    line = gh_line.Line(guard.login, guard.root)
    deadline = time.time() + (patience if most is None else min(patience, most))
    try:
        p, status, headers, lim = _in_line(argv, args, resource, guard, call, line, deadline, env, cwd, timeout, input,
                                           answered, _elapsed)
    finally:
        line.close()
    if lim is not None:
        if check:
            raise lim
        return subprocess.CompletedProcess(argv, EX_LIMITED, p.stdout if p else "", str(lim))
    if p is None:
        return None
    cmd = [str(a) for a in args[:2]]  # "pr view", "issue list", "api graphql", "api": a bounded key, never a path
    cmd = cmd[:1] + (["graphql"] if resource == "graphql" else ["rate_limit"] if args[:2] == ["api", "rate_limit"] else []) \
        if cmd[:1] == ["api"] else cmd
    caller = " ".join([program, *cmd])
    _save("the count of a call", guard.observe, resource, status if status else (200 if p.returncode == 0 else None), headers, caller)
    if check and p.returncode:
        msg = f"{' '.join(map(str, argv[:5]))}: {scrub(p.stderr or p.stdout)[-300:]}"
        raise (NotFound if status == 404 or "(HTTP 404)" in (p.stderr or "") else GitHubError)(msg, status)
    return p


def turn_for_typed(args) -> str:
    """A turn for a gh command that a person, a script or a skill started: the process that asks becomes gh itself
    (bin/gh-stand-in, #743). "" when it has its turn, else why it goes out uncounted."""
    guard = guard_for()
    if guard.login == "anonymous":
        return ""  # without a login gh asks GitHub nothing
    resource, longest = resource_of(args), gh_line.setting("gh_wait_max_seconds")
    call, most, told = gh_line.describe(args, resource, "gh", seconds=longest), longest, False
    if sys.stdin and sys.stdin.isatty():  # a person waits: first in line, and not for long. A script waits as the kit does
        call, most = replace(call, rank=gh_line.FIRST), gh_line.patience("gh")
    line, deadline = gh_line.Line(guard.login, guard.root, lock_seconds=gh_line.patience("gh")), time.time() + most
    try:
        while True:
            ticket, lim = _turn(guard, resource, call, line, deadline)
            if lim is None:
                break
            if lim.until > deadline:
                _save("a call without a turn", line.around, call)
                return f"{lim}" + (f", {lim.reason}" if lim.reason else "")
            if not told:
                told = True
                print(f"gh: waits for GitHub: {lim}", file=sys.stderr, flush=True)
            time.sleep(max(0.0, min(lim.until - time.time(), gh_line.setting("gh_line_stale_seconds"))))
    finally:
        line.close()
    _note_the_end(line, ticket)
    return ""


def _note_the_end(line, ticket):
    """Start a program that reports the end of this process, which becomes gh. A new program and not a fork: SQLite can crash
    in a fork on macOS. It has no part in the terminal or in gh's output, so nobody waits for it."""
    with suppress(OSError):  # without it the call is counted all the same: the line closes it when the process is gone
        subprocess.Popen([sys.executable, "-ISB", gh_line.__file__, str(line.path), str(ticket), str(os.getpid())],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def low_water(resource="graphql", env=None) -> bool:
    """True when this account has under 10% of `resource` left: optional reads (scout, builds) should wait."""
    return guard_for(env).low(resource)


# ---------- conditional reads ----------

def _upper(v):
    return v.upper() if isinstance(v, str) else v


def _has_patch(obj):
    if isinstance(obj, dict):
        return "patch" in obj or any(_has_patch(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_patch(v) for v in obj)
    return False


_NEXT_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


def _next_path(link):
    m = _NEXT_RE.search(link or "")
    return re.sub(r"^https?://[^/]+/(?:api/v3/)?", "", m.group(1)) if m else None


def _shape_id(project):
    """Name and code of a projection, so cached bodies of an older projection are never read back."""
    if not project:
        return "raw"
    code = getattr(project, "__code__", None)
    digest = hashlib.sha256((code.co_code + repr(code.co_consts).encode()) if code else b"").hexdigest()[:10]
    return f"{getattr(project, '__qualname__', 'projected')}.{digest}"


class Client:
    """Reads one repo through conditional requests and an on-disk cache shared by every process of the repo.
    Each account has its own cache folder, so one token never reads another token's answers."""

    oldest = math.inf  # when the oldest answer was fetched that this client handed out; a caller may set it back

    def _hand_out(self, entry):
        self.oldest = min(self.oldest, entry.get("fetched", 0))
        return entry

    def __init__(self, repo, work, env=None):
        self.repo = repo
        self.env = env
        self.login = login_for(env)
        self.cache = Path(work) / "gh-cache" / hashlib.sha256(self.login.encode()).hexdigest()[:16]
        self.dry = bool(os.environ.get("PR_CHAIN_DRY"))

    # -- the cache --

    def _file(self, key):
        return self.cache / (_safe(key) + ".json") if len(_safe(key)) < 120 else \
            self.cache / (hashlib.sha256(key.encode()).hexdigest() + ".json")

    def _load(self, key):
        try:
            return json.loads(self._file(key).read_text())
        except (OSError, ValueError):
            return None

    def _store(self, key, entry):
        if self.dry:
            return
        if _has_patch(entry.get("body")):
            raise GitHubError(f"refusing to cache a diff patch for {key}")

        def write():
            private_dir(self.cache.parent)
            private_dir(self.cache)
            write_json_atomic(self._file(key), entry)
        _save("the shared copy of a read", write)

    @contextmanager
    def _key_lock(self, key):
        """One process makes a read while the others wait for its answer, but not for long: it may be in line for an hour,
        behind callers that go first, and the others have their own place and patience (#731)."""
        if self.dry:
            yield True
            return
        private_dir(self.cache.parent)
        most, mine = gh_line.setting("gh_same_read_wait_seconds"), getattr(_WAIT, "most", None)
        with _locked(self.cache / ("." + hashlib.sha256(key.encode()).hexdigest()[:16] + ".lock"),
                     most if mine is None else min(most, mine), needed=False) as acquired:
            yield acquired

    def _may_send(self, key, kept):
        """Ask when a turn has come: True, and `kept` holds the right to send this read until the read ends; False while
        another process that also has a turn sends it. It never waits, because a turn that waits is one nobody else can use,
        and one that only stands in line holds nobody up: whoever gets a turn first sends (#742)."""
        with wait_at_most(0), ExitStack() as attempt:
            if attempt.enter_context(self._key_lock(key + "#sending")):
                kept.push(attempt.pop_all())
                return True
        return False

    # -- reads --

    def get(self, path, max_age=15, project=None, stale=None):
        """GET `path` (a REST path under the API root). An answer younger than max_age is returned without a request;
        otherwise the request carries the stored ETag and a 304 returns the stored body at no rate-limit cost.
        project(body) keeps only what callers read; stale(body) forces a re-read (e.g. mergeable_state unknown)."""
        return self._get(path, max_age, project, stale)["body"]

    def _get(self, path, max_age, project, stale):
        key = path + "#" + _shape_id(project)  # one key per shape: a changed projection never serves an old shape
        asked, sending, sent, theirs = time.time(), False, 0.0, None

        def usable(entry, since):
            return bool(entry and "body" in entry and since and not (stale and stale(entry["body"])))

        entry = self._load(key)
        if usable(entry, entry and time.time() - entry.get("fetched", 0) < max_age):
            return self._hand_out(entry)
        with self._key_lock(key), ExitStack() as kept:
            entry = self._load(key)
            if usable(entry, entry and (time.time() - entry.get("fetched", 0) < max_age or entry.get("sent", 0) > asked)):
                return self._hand_out(entry)

            def answered():
                """This read's turn has come. Another process may have sent the same one since it was asked for (#731)."""
                nonlocal sending, sent, theirs
                sending = sending or self._may_send(key, kept)
                sent, theirs = time.time(), self._load(key)
                if usable(theirs, theirs and theirs.get("sent", 0) > asked):
                    return True
                return False if sending else None
            args = ["api", "-i", path]
            if entry and entry.get("etag") and "body" in entry:
                args[2:2] = ["-H", f"If-None-Match: {entry['etag']}"]
            p = run(args, env=self.env, answered=answered)
            if p is None:
                return theirs
            if p.returncode == EX_LIMITED:
                g = guard_for(self.env)
                g.check("core")  # raises Limited with the block's end
                raise Limited("core", time.time() + gh_line.setting("gh_block_min_seconds"))
            status, headers, body = _parse_include(p.stdout)
            if status == 304 and entry and "body" in entry:
                entry.update(fetched=time.time(), sent=sent)
                self._store(key, entry)
                return entry
            if status == 200:
                data = json.loads(body or "null")
                entry = {"etag": headers.get("etag", ""), "fetched": time.time(), "sent": sent, "link": headers.get("link", ""),
                         "body": project(data) if project else data}
                self._store(key, entry)
                return entry
            msg = f"GET {path}: HTTP {status}: {scrub(p.stderr or body)[-300:]}"
            raise (NotFound if status == 404 else GitHubError)(msg, status)

    def _query(self, key, max_age, read):
        """The answer of a GraphQL read, made once for all processes that want it at the same time, as _get does (#731).
        read(answered) returns the body, or None when answered() told it that another process has the answer."""
        asked, sending, sent, theirs = time.time(), False, 0.0, None

        entry = self._load(key)
        if entry and "body" in entry and time.time() - entry.get("fetched", 0) < max_age:
            return self._hand_out(entry)["body"]
        with self._key_lock(key), ExitStack() as kept:
            entry = self._load(key)
            if entry and "body" in entry and (time.time() - entry.get("fetched", 0) < max_age or entry.get("sent", 0) > asked):
                return self._hand_out(entry)["body"]

            def answered():
                nonlocal sending, sent, theirs
                sending = sending or self._may_send(key, kept)
                sent, theirs = time.time(), self._load(key)
                if theirs and "body" in theirs and theirs.get("sent", 0) > asked:
                    return True
                return False if sending else None
            body = read(answered)
            if body is None:
                return theirs["body"]
            self._store(key, {"fetched": time.time(), "sent": sent, "body": body})
            return body

    def get_forever(self, path, project=None):
        """Data that cannot change (a head SHA's file list): read once, never asked again."""
        entry = self._load("forever:" + path)
        if entry and "body" in entry:
            return entry["body"]
        body = self.get(path, max_age=0, project=project)
        self._store("forever:" + path, {"fetched": time.time(), "body": body})
        return body

    def get_pages(self, path, max_pages, max_age=15, project=None, items=None, limit=None):
        """Every page of a list, each page its own conditional read. items: the key holding the list when the
        answer is an object (check runs). limit: the first `limit` items, like `gh ... --limit`. A list that still
        has a next page after max_pages, short of limit, raises: never a silently short list."""
        out, page, total = [], path, None
        for _ in range(max_pages):
            entry = self._get(page, max_age, project, None)
            body = entry["body"]
            if items:
                total = body.get("total_count", total)
                body = body.get(items) or []
            out.extend(body)
            page = _next_path(entry.get("link"))
            if not page or (limit and len(out) >= limit):
                break
        else:
            if page:
                raise GitHubError(f"GET {path}: more than {max_pages} pages; not returning a partial list")
        if limit:
            return out[:limit]
        if items and total is not None and total > len(out):
            raise GitHubError(f"GET {path}: {len(out)} of {total} {items} read; not returning a partial list")
        return out

    # -- the shapes the chain reads --

    @staticmethod
    def _pr_item(p):
        head, base = p.get("head") or {}, p.get("base") or {}
        hrepo, brepo = head.get("repo") or {}, base.get("repo") or {}
        return {"number": p["number"], "title": p.get("title") or "", "body": p.get("body") or "",
                "state": p.get("state"), "draft": bool(p.get("draft")), "user": (p.get("user") or {}).get("login"),
                "labels": [lb.get("name") for lb in p.get("labels") or []], "head_ref": head.get("ref"),
                "head_sha": head.get("sha"), "base_ref": base.get("ref"), "head_repo": hrepo.get("full_name"),
                "base_repo": brepo.get("full_name"), "updated_at": p.get("updated_at"),
                "merged_at": p.get("merged_at"), "closed_at": p.get("closed_at"), "merged": p.get("merged"),
                "mergeable_state": p.get("mergeable_state")}

    @classmethod
    def _pr_page(cls, body):
        return [cls._pr_item(p) for p in body]

    @staticmethod
    def _shape(it):
        state = "MERGED" if it.get("merged") or it.get("merged_at") else _upper(it.get("state"))
        out = {"number": it["number"], "title": it["title"], "body": it["body"], "state": state,
               "isDraft": it["draft"], "author": {"login": it["user"]}, "labels": [{"name": n} for n in it["labels"]],
               "headRefName": it["head_ref"], "headRefOid": it["head_sha"], "baseRefName": it["base_ref"],
               "isCrossRepository": not it["head_repo"] or it["head_repo"] != it["base_repo"],
               "updatedAt": it["updated_at"], "mergedAt": it["merged_at"], "closedAt": it["closed_at"]}
        if it.get("mergeable_state") is not None:
            out["mergeStateStatus"] = _upper(it["mergeable_state"])
        return out

    def files(self, n, sha):
        """A head SHA's changed files, read once: [{path, additions, deletions}]. Never the patch."""
        def project(body):
            return [{"path": f.get("filename"), "additions": f.get("additions", 0), "deletions": f.get("deletions", 0)}
                    for f in body]
        key = f"repos/{self.repo}/pulls/{n}/files?per_page=100#sha={sha}"
        entry = self._load("forever:" + key)
        if entry and "body" in entry:
            return entry["body"]
        rows = self.get_pages(f"repos/{self.repo}/pulls/{n}/files?per_page=100", max_pages=30, max_age=0,
                              project=project)
        self._store("forever:" + key, {"fetched": time.time(), "body": rows})
        return rows

    def pr(self, n, max_age=15):
        """One PR in `gh pr view --json` shape: state, mergeStateStatus, labels, heads, dates."""
        entry = self._get(f"repos/{self.repo}/pulls/{n}", max_age, self._pr_item, None)
        if entry["body"].get("mergeable_state") in (None, "unknown") and time.time() - entry.get("fetched", 0) > 30:
            entry = self._get(f"repos/{self.repo}/pulls/{n}", 0, self._pr_item, None)
        return self._shape(entry["body"])

    def prs(self, state="open", max_pages=10, files=False, merge_state=False, links=False, max_age=15, limit=None, *, fresh_links=False):
        """PRs in `gh pr list --json` shape. files: add files/additions/deletions/changedFiles (per head SHA, read
        once). merge_state: add mergeStateStatus (one conditional read per PR). links: add closingIssuesReferences,
        reviewDecision and (unless merge_state) mergeStateStatus from pr_links() (GraphQL, open PRs, up to 10 min old;
        fresh_links: no older than max_age)."""
        rows = self.get_pages(f"repos/{self.repo}/pulls?state={state}&per_page=100", max_pages, max_age,
                              project=self._pr_page, limit=limit)
        out = [self._shape(it) for it in rows]
        link_map = (self.pr_links(max_age=max_age, allow_stale=False) if fresh_links else self.pr_links()) if links else {}
        for pr in out:
            if files:
                fl = self.files(pr["number"], pr["headRefOid"])
                pr.update(files=fl, additions=sum(f["additions"] for f in fl),
                          deletions=sum(f["deletions"] for f in fl), changedFiles=len(fl))
            if merge_state:
                pr["mergeStateStatus"] = self.pr(pr["number"], max_age=120).get("mergeStateStatus") or "UNKNOWN"
            if links:  # a PR newer than the last links read has none yet: no closing refs, merge state unknown
                extra = {"closingIssuesReferences": [], "reviewDecision": None, "mergeStateStatus": "UNKNOWN",
                         **link_map.get(pr["number"], {})}
                pr.update({k: v for k, v in extra.items() if k != "mergeStateStatus" or "mergeStateStatus" not in pr})
                pr["mergeStateStatus"] = pr["mergeStateStatus"] or "UNKNOWN"
        return out

    def checks(self, sha, max_age=15, settled_max_age=None):
        """Check runs and commit statuses for a head SHA in statusCheckRollup shape, values upper-cased to GraphQL's
        names; a running check keeps conclusion None. Every page is read; a short read raises.
        settled_max_age: once every check of this SHA had finished, re-read it at most this often (the board's lists;
        the chain's CI waits leave it None and stay at max_age)."""
        if settled_max_age and self._load(f"settled:{sha}"):
            max_age = max(max_age, settled_max_age)
        def runs_page(body):
            return {"total_count": body.get("total_count"),
                    "check_runs": [{"name": c.get("name"), "status": c.get("status"), "conclusion": c.get("conclusion"),
                                    "started_at": c.get("started_at"), "created_at": c.get("created_at"),
                                    "html_url": c.get("html_url"),
                                    "id": c.get("id")} for c in body.get("check_runs") or []]}

        def status_page(body):
            return {"total_count": body.get("total_count"),
                    "statuses": [{"context": s.get("context"), "state": s.get("state"),
                                  "created_at": s.get("created_at"), "target_url": s.get("target_url")}
                                 for s in body.get("statuses") or []]}
        runs = self.get_pages(f"repos/{self.repo}/commits/{sha}/check-runs?per_page=100", 10, max_age,
                              project=runs_page, items="check_runs")
        stats = self.get_pages(f"repos/{self.repo}/commits/{sha}/status?per_page=100", 10, max_age,
                               project=status_page, items="statuses")
        if runs or stats:
            done = all(c["status"] == "completed" for c in runs) and all(s["state"] != "pending" for s in stats)
            if done:
                self._store(f"settled:{sha}", {"fetched": time.time(), "body": True})
        out = [{"__typename": "CheckRun", "name": c["name"], "status": _upper(c["status"]),
                "conclusion": _upper(c["conclusion"]), "startedAt": c["started_at"],
                "createdAt": c.get("created_at"), "detailsUrl": c["html_url"],
                "databaseId": c["id"]} for c in runs]
        out += [{"__typename": "StatusContext", "context": s["context"], "state": _upper(s["state"]),
                 "createdAt": s["created_at"], "targetUrl": s["target_url"]} for s in stats]
        return out

    def issues(self, state="open", max_pages=10, max_age=15, limit=None):
        """Issues (not PRs) in `gh issue list --json` shape: number, title, state, stateReason, labels, assignees,
        author, createdAt, updatedAt, closedAt. Never the body (lists stay small on disk)."""
        def project(body):
            return [{"number": i["number"], "title": i.get("title") or "", "state": _upper(i.get("state")),
                     "stateReason": _upper(i.get("state_reason")),
                     "labels": [{"name": lb.get("name")} for lb in i.get("labels") or []],
                     "assignees": [{"login": a.get("login")} for a in i.get("assignees") or []],
                     "author": {"login": (i.get("user") or {}).get("login")}, "createdAt": i.get("created_at"),
                     "updatedAt": i.get("updated_at"), "closedAt": i.get("closed_at")}
                    for i in body if "pull_request" not in i]
        return self.get_pages(f"repos/{self.repo}/issues?state={state}&per_page=100", max_pages, max_age,
                              project=project, limit=limit)

    def issue(self, number, max_age=15):
        """One issue's current state, labels, and assignees in the shape the shared picker reads."""
        if type(number) is not int or number < 1:
            raise ValueError("issue number must be a positive integer")

        def project(row):
            if not isinstance(row, dict) or row.get("number") != number:
                raise GitHubError(f"issue #{number} read returned a different resource")
            return {"number": number, "state": _upper(row.get("state")),
                    "labels": [{"name": label.get("name")} for label in row.get("labels") or []],
                    "assignees": [{"login": assignee.get("login")} for assignee in row.get("assignees") or []]}

        return self.get(f"repos/{self.repo}/issues/{number}", max_age=max_age, project=project)

    ISSUE_DEPENDENCIES_QUERY = ("query($owner:String!,$name:String!,$after:String){repository(owner:$owner,name:$name){"
                                "issues(states:OPEN,first:100,after:$after){pageInfo{hasNextPage endCursor}"
                                "nodes{number issueDependenciesSummary{blockedBy}}}}}")

    def issue_dependency_counts(self, max_pages=1000, max_age=15):
        """Map every open issue to its open native blocker count, bounded to 1,000 pages of 100 issues."""
        if type(max_pages) is not int or not 1 <= max_pages <= 1000:
            raise ValueError("issue dependency page limit must be from 1 through 1000")
        body = self._query(f"graphql:issue-dependency-counts:{self.repo}", max_age,
                           lambda answered: self._dependency_counts(max_pages, answered))
        return {int(number): count for number, count in body.items()}

    def _dependency_counts(self, max_pages, answered):
        owner, name = self.repo.split("/", 1)
        out, after = {}, None
        for _ in range(max_pages):
            args = ["api", "graphql", "-f", f"query={self.ISSUE_DEPENDENCIES_QUERY}", "-f", f"owner={owner}",
                    "-f", f"name={name}"] + (["-f", f"after={after}"] if after else [])
            p = run(args, env=self.env, check=True, answered=None if after else answered)
            if p is None:
                return None
            response = json.loads(p.stdout or "null")
            if not isinstance(response, dict) or response.get("errors"):
                detail = (response.get("errors") or [{}])[0].get("message", "invalid GraphQL response") \
                    if isinstance(response, dict) else "invalid GraphQL response"
                raise GitHubError(f"GraphQL issue dependency query failed: {str(detail)[:160]}")
            try:
                connection = response["data"]["repository"]["issues"]
                nodes, page_info = connection["nodes"], connection["pageInfo"]
            except (KeyError, TypeError) as exc:
                raise GitHubError("GraphQL issue dependency query returned an incomplete page") from exc
            if not isinstance(nodes, list) or not isinstance(page_info, dict) \
                    or type(page_info.get("hasNextPage")) is not bool:
                raise GitHubError("GraphQL issue dependency query returned an invalid page")
            for issue in nodes:
                if not isinstance(issue, dict) or type(issue.get("number")) is not int or issue["number"] < 1:
                    raise GitHubError("GraphQL issue dependency query returned an invalid issue")
                summary = issue.get("issueDependenciesSummary")
                count = summary.get("blockedBy") if isinstance(summary, dict) else None
                if type(count) is not int or count < 0 or issue["number"] in out:
                    raise GitHubError("GraphQL issue dependency query returned an invalid blocker count")
                out[issue["number"]] = count
            if not page_info["hasNextPage"]:
                break
            after = page_info.get("endCursor")
            if not isinstance(after, str) or not after:
                raise GitHubError("GraphQL issue dependency query omitted its next-page cursor")
        else:
            raise GitHubError("could not verify all open issue dependencies within the page limit")
        return {str(number): count for number, count in out.items()}

    LINKS_QUERY = ("query($owner:String!,$name:String!,$after:String){repository(owner:$owner,name:$name){"
                   "pullRequests(states:OPEN,first:100,after:$after){pageInfo{hasNextPage endCursor}"
                   "nodes{number reviewDecision mergeStateStatus closingIssuesReferences(first:25){"
                   "nodes{number repository{nameWithOwner}}}}}}}")

    def pr_links(self, max_age=600, *, allow_stale=True):
        """{pr number: {closingIssuesReferences, reviewDecision, mergeStateStatus}} for open PRs. REST has the first
        two nowhere and the last one PR at a time, so this is one
        GraphQL query, read at most every max_age seconds. While GraphQL is blocked the last good answer is used;
        with none, Limited is raised, never an empty answer."""
        key = f"graphql:pr-links:{self.repo}"
        try:
            body = self._query(key, max_age, lambda answered: self._links(allow_stale, answered))
        except Limited:
            entry = self._load(key)
            if not (allow_stale and entry and "body" in entry):
                raise
            body = entry["body"]
        return {int(k): v for k, v in body.items()}

    def _links(self, allow_stale, answered):
        owner, name = self.repo.split("/", 1)
        out, after = {}, None
        for _ in range(20):
            args = ["api", "graphql", "-f", f"query={self.LINKS_QUERY}", "-f", f"owner={owner}", "-f",
                    f"name={name}"] + (["-f", f"after={after}"] if after else [])
            p = run(args, env=self.env, check=True, answered=None if after else answered)
            if p is None:
                return None
            conn = json.loads(p.stdout)["data"]["repository"]["pullRequests"]
            for node in conn["nodes"]:
                out[str(node["number"])] = {
                    "closingIssuesReferences": [
                        ({"number": x["number"]}
                         | ({"repository": (x.get("repository") or {}).get("nameWithOwner")}
                            if "repository" in x else {}))
                        for x in (node.get("closingIssuesReferences") or {}).get("nodes") or []
                    ],
                    "reviewDecision": node.get("reviewDecision"), "mergeStateStatus": node.get("mergeStateStatus")}
            if not conn["pageInfo"]["hasNextPage"]:
                break
            after = conn["pageInfo"]["endCursor"]
        else:
            if not allow_stale:
                raise GitHubError("could not verify all open pull-request links within the page limit")
        return out
