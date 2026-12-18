"""How pr-chain processes talk to GitHub (#353, spec docs/specs/353-github-client.md).

`_invoke()` is the only place a `gh` process starts. It records call metadata; `run()` serializes GraphQL requests per
account on this host and applies account-wide primary limits plus caller-local secondary limits. `Client` reads through
conditional REST requests: a 304 answer costs no rate limit, so polling an unchanged repo is free.

gh stays the transport: it owns authentication, hosts and proxies. Tokens are held in memory only; the guard and the
cache are keyed by the account's login, never by the token.
"""
from __future__ import annotations

import fcntl
import hashlib
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager, nullcontext
from email.utils import parsedate_to_datetime
from pathlib import Path

from atomic import write_json_atomic

EX_LIMITED = 75  # EX_TEMPFAIL: GitHub said stop; try again after the block
SECONDARY_FIRST = 60  # seconds: GitHub asks for at least a minute when it gives no Retry-After
SECONDARY_MAX = 900
MIN_BLOCK = 60  # secondary limits without Retry-After get a one-minute minimum before exponential backoff
CORRUPT_BLOCK = 60
LOW_WATER = 0.10
RESOURCES = ("core", "graphql")
CALL_LOG_WINDOW = 3600

LIMIT_RE = re.compile(r"API rate limit|rate limit (?:already )?exceeded|secondary rate limit|abuse detection|"
                      r"GitHub rate limit: paused", re.IGNORECASE)
SECRET_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----"
    r"|\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"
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


def account_key(login) -> str:
    """A stable hashed account label for local traffic reports."""
    return hashlib.sha256(str(login or "unknown").encode()).hexdigest()[:12]


def set_caller(name, replace=False) -> str:
    """Set the caller identity; child processes inherit it unless they start a separate service."""
    caller = os.environ.get("PR_CHAIN_GH_CALLER")
    if replace or not caller:
        caller = f"{name}-{os.getpid()}"
        os.environ["PR_CHAIN_GH_CALLER"] = caller
    return caller


def _caller_scope(env=None):
    value = _merged_env(env).get("PR_CHAIN_GH_CALLER") or os.environ.get("PR_CHAIN_GH_CALLER")
    if not value:
        return None
    return re.sub(r"[^A-Za-z0-9_.:-]", "_", scrub(str(value)))[:120]


def _caller_name():
    frame = inspect.currentframe()
    try:
        frame = frame.f_back if frame else None
        own_file = Path(__file__).resolve()
        while frame and (Path(frame.f_code.co_filename).resolve() == own_file
                         or (Path(frame.f_code.co_filename).name == "pr-chain" and frame.f_code.co_name == "sh")):
            frame = frame.f_back
        if not frame:
            return "unknown"
        return scrub(f"{Path(frame.f_code.co_filename).name}:{frame.f_code.co_name}")[:120]
    finally:
        del frame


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
        return subprocess.run(argv, env=env, cwd=cwd, timeout=timeout, input=input, capture_output=True, text=True,
                              check=False)
    except FileNotFoundError:
        return subprocess.CompletedProcess(argv, 127, "", f"{argv[0]}: command not found")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", f"{' '.join(map(str, argv[:5]))}: timed out after {timeout} s")


_SPAWN = [_default_spawn]
_CALL_LOG_WARNING = False


def set_spawn(fn):
    """Install the process runner every gh start uses (bin/pr-chain installs its process-group-aware one; tests a stub).
    fn(argv, env=None, cwd=None, timeout=300, input=None) -> CompletedProcess."""
    _SPAWN[0] = fn or _default_spawn


def _record_call(args, env, account, started, result):
    now = time.time()
    row = {"at": now, "kind": kind_of(args), "caller": _caller_name(),
           "caller_id": _caller_scope(env) or f"pid-{os.getpid()}",
           "account": account_key(account) if account else "unknown",
           "duration_ms": round((time.monotonic() - started) * 1000, 3),
           "exit_code": getattr(result, "returncode", None)}
    path = state_dir() / "gh-calls.jsonl"
    lock = state_dir() / ".gh-calls.lock"
    private_dir(path.parent)
    with _locked(lock):
        if path.exists():
            with path.open(encoding="utf-8") as fh:
                first = fh.readline()
            try:
                expired = float(json.loads(first)["at"]) < now - CALL_LOG_WINDOW
            except (ValueError, KeyError, TypeError):
                expired = False
            if expired:
                lines = path.read_text(encoding="utf-8").splitlines()
                retained = []
                for line in lines:
                    try:
                        if float(json.loads(line)["at"]) >= now - CALL_LOG_WINDOW:
                            retained.append(line)
                    except (ValueError, KeyError, TypeError):
                        continue
                path.write_text("\n".join(retained) + ("\n" if retained else ""), encoding="utf-8")
        with path.open("a", encoding="utf-8") as fh:
            os.chmod(path, 0o600)
            fh.write(json.dumps(row, separators=(",", ":")) + "\n")


def _invoke(argv, env=None, cwd=None, timeout=300, input=None, account=None):
    global _CALL_LOG_WARNING
    started = time.monotonic()
    result = None
    try:
        result = _SPAWN[0](argv, env=env, cwd=cwd, timeout=timeout, input=input)
        return result
    finally:
        try:
            _record_call(argv[1:], env, account, started, result)
        except OSError:
            if not _CALL_LOG_WARNING:
                print("pr-chain: warning: GitHub call telemetry could not be written", file=sys.stderr, flush=True)
                _CALL_LOG_WARNING = True


def call_log(now=None, window=CALL_LOG_WINDOW):
    """Return the shared call records from the last `window` seconds, pruning older rows."""
    now = time.time() if now is None else float(now)
    cutoff = now - max(0, float(window))
    path = state_dir() / "gh-calls.jsonl"
    rows, retained = [], []
    with _locked(state_dir() / ".gh-calls.lock"):
        if not path.exists():
            return []
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        for line in lines:
            try:
                row = json.loads(line)
                stamp = float(row["at"])
            except (ValueError, KeyError, TypeError):
                continue
            if stamp >= cutoff:
                retained.append(line)
                if stamp <= now:
                    rows.append(row)
        if len(retained) != len(lines):
            path.write_text("\n".join(retained) + ("\n" if retained else ""), encoding="utf-8")
            os.chmod(path, 0o600)
    return sorted(rows, key=lambda row: row["at"])


def call_summary(now=None, window=CALL_LOG_WINDOW):
    """Per account, report the GraphQL minute with the most calls in the rolling window."""
    minutes = {}
    totals = {}
    for row in call_log(now=now, window=window):
        account = row.get("account", "unknown")
        totals[account] = totals.get(account, 0) + 1
        if row.get("kind") == "GraphQL":
            minute = int(float(row["at"]) // 60) * 60
            counts = minutes.setdefault(account, {})
            counts[minute] = counts.get(minute, 0) + 1
    summary = {}
    for account, calls in totals.items():
        counts = minutes.get(account, {})
        busiest = max(counts, key=lambda minute: (counts[minute], minute)) if counts else None
        summary[account] = {"calls": calls, "busiest_graphql_minute":
                            ({"start": busiest, "calls": counts[busiest]} if busiest is not None else None)}
    return summary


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
        p = _invoke([gh_bin(), "auth", "token"], env=e, timeout=20)
        _LOGIN_MEMO[memo] = (p.stdout or "").strip() if p.returncode == 0 else ""
    return _LOGIN_MEMO[memo]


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
    p = _invoke([gh_bin(), "api", "user", "--jq", ".login"], env=e, timeout=30)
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
def _locked(path):
    private_dir(Path(path).parent)
    with open(path, "a") as fh:
        os.chmod(path, 0o600)
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


class Guard:
    """Account-wide primary budgets and caller-local secondary pause state."""

    def __init__(self, login, root=None, caller=None):
        self.login = login
        self.root = Path(root) if root else state_dir() / "gh-limit"
        self.caller = caller

    def _path(self, resource):
        return self.root / f"{_safe(self.login)}.{resource}.json"

    def _caller_path(self, resource):
        if not self.caller:
            return None
        caller = hashlib.sha256(self.caller.encode()).hexdigest()[:20]
        return self.root / "callers" / f"{_safe(self.login)}.{caller}.{resource}.json"

    def _shared_applies(self, data):
        return not self.caller or data.get("kind") != "secondary" or data.get("reason") == "guard file unreadable"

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
            except OSError:
                pass
            return data

    def _read_caller(self, resource):
        path = self._caller_path(resource)
        if path is None:
            return {}
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            now = time.time()
            data = {"blocked_until": now + CORRUPT_BLOCK, "kind": "secondary", "reason": "caller guard unreadable",
                    "strikes": 0}
            try:
                private_dir(path.parent)
                write_json_atomic(path, data)
            except OSError:
                pass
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
                data.update(hour=hour, requests=0, not_modified=0, limited=0)
            fn(data, now)
            write_json_atomic(self._path(resource), data)
            return data

    def _update_caller(self, resource, fn):
        path = self._caller_path(resource)
        if path is None:
            return self._update(resource, fn)
        private_dir(path.parent)
        with _locked(self.root / ".lock"):
            data = self._read_caller(resource)
            now = time.time()
            hour = int(now // 3600)
            if data.get("hour") != hour:
                data["prev"] = {k: data.get(k, 0) for k in ("requests", "not_modified", "limited")}
                data.update(hour=hour, requests=0, not_modified=0, limited=0)
            fn(data, now)
            write_json_atomic(path, data)
            return data

    def check(self, resource=None):
        """Raise Limited while `resource` (or, for None, either resource) is blocked. Never touches the network."""
        now = time.time()
        for r in (resource,) if resource else RESOURCES:
            d = self._read(r)
            if d.get("blocked_until", 0) > now and self._shared_applies(d):
                raise Limited(r, d["blocked_until"], d.get("kind", "secondary"), d.get("reason", ""))
            caller = self._read_caller(r)
            if caller.get("blocked_until", 0) > now:
                raise Limited(r, caller["blocked_until"], caller.get("kind", "secondary"), caller.get("reason", ""))

    def observe(self, resource, status=None, headers=None):
        """Count one request and record the budget GitHub reported."""
        headers = headers or {}
        resource = headers.get("x-ratelimit-resource") or resource
        if resource not in RESOURCES:
            return

        def f(d, now):
            d["requests"] = d.get("requests", 0) + 1
            if status == 304:
                d["not_modified"] = d.get("not_modified", 0) + 1
            for h, k in (("x-ratelimit-remaining", "remaining"), ("x-ratelimit-limit", "limit"),
                         ("x-ratelimit-reset", "reset")):
                if headers.get(h, "").isdigit():
                    d[k] = int(headers[h])
            if status is not None and status < 400 and d.get("blocked_until", 0) <= now:
                d["strikes"] = 0
        self._update(resource, f)
        if self.caller and status is not None and status < 400:
            local = self._read_caller(resource)
            if local.get("strikes") and local.get("blocked_until", 0) <= time.time():
                self._update_caller(resource, lambda data, now: data.update(strikes=0)
                                    if data.get("blocked_until", 0) <= now else None)

    def record_budget(self, resource, remaining, limit, reset):
        """Budget read from GET /rate_limit (free), so low water works for GraphQL, whose gh calls print no headers."""
        def f(d, now):
            d.update(remaining=int(remaining), limit=int(limit), reset=int(reset), budget_read=now)
        self._update(resource, f)

    def trip(self, resource, kind, until=None, reason=""):
        """Start or extend a block. Secondary limits are local to a caller when its loop identity is known."""
        out = {}

        def f(d, now):
            strikes = d.get("strikes", 0) + (1 if kind == "secondary" else 0)
            end = until if until is not None else now + min(SECONDARY_FIRST * 2 ** max(strikes - 1, 0), SECONDARY_MAX)
            if not (self.caller and kind == "secondary" and until is not None):
                end = max(end, now + MIN_BLOCK)
            end = max(end, d.get("blocked_until", 0))
            d.update(blocked_until=end, kind=kind, reason=scrub(reason)[-200:], strikes=strikes, tripped=now,
                     limited=d.get("limited", 0) + 1)
            out["until"] = end
        if self.caller and kind == "secondary":
            self._update_caller(resource, f)
        else:
            self._update(resource, f)
        return out["until"]

    def low(self, resource):
        """Under LOW_WATER of the resource's budget left (as last seen), before its reset."""
        d = self._read(resource)
        lim, rem = d.get("limit"), d.get("remaining")
        return bool(lim) and rem is not None and rem < LOW_WATER * lim and d.get("reset", 0) > time.time()

    def state(self):
        states = {}
        for resource in RESOURCES:
            shared = self._read(resource)
            if self.caller and not self._shared_applies(shared):
                shared = {**shared, "blocked_until": 0}
            caller = self._read_caller(resource)
            states[resource] = caller if caller.get("blocked_until", 0) > shared.get("blocked_until", 0) else shared
        return states


def guard_for(env=None) -> Guard:
    return Guard(login_for(env), caller=_caller_scope(env))


@contextmanager
def _graphql_lock(login):
    """Serialize GraphQL requests for one account across all kit processes on this host."""
    key = account_key(login)
    with _locked(state_dir() / "gh-graphql" / f"{key}.lock"):
        yield


def accounts() -> dict:
    """Every account with a guard file on this host: {login: {resource: state}} (for status and doctor)."""
    root = state_dir() / "gh-limit"
    out: dict = {}
    for f in sorted(root.glob("*.json")) if root.exists() else []:
        login, _, resource = f.stem.rpartition(".")
        if resource in RESOURCES and login:
            out.setdefault(login, {})[resource] = Guard(login, root)._read(resource)
    return out


def paused_until(env=None, resources=RESOURCES) -> float:
    """When this caller's latest active resource block ends; 0 when none is active."""
    g, now = guard_for(env), time.time()
    return max([0] + [d.get("blocked_until", 0) for r, d in g.state().items() if r in resources
                      and d.get("blocked_until", 0) > now])


# ---------- which budget a gh command spends ----------

_API_VALUE_FLAGS = {"-X", "--method", "-H", "--header", "-f", "--raw-field", "-F", "--field", "-q", "--jq", "-t",
                    "--template", "--input", "--cache", "-p", "--preview", "--hostname"}


def resource_of(args):
    """'core' for a REST `gh api` path, 'graphql' for GraphQL API and query subcommands, None
    (spends either) for anything else: writes and other subcommands."""
    a = [str(x) for x in args]
    if a[:1] == ["api"]:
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
    if len(a) > 1 and a[0] in ("pr", "issue", "repo") and a[1] in ("list", "view", "status"):
        return "graphql"
    return None


def kind_of(args):
    """REST or GraphQL for the GitHub CLI operation, for a metadata-only local call log."""
    return "GraphQL" if resource_of(args) == "graphql" else "REST"


# ---------- request classification and guarded execution ----------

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


def rate_limit(env=None, account=None) -> dict:
    """GET /rate_limit, which counts against no limit; records both resources' budgets in the guard.
    {} when it cannot be read."""
    e = _merged_env(env)
    account = account or login_for(env)
    p = _invoke([gh_bin(), "api", "rate_limit"], env=e, timeout=30, account=account)
    try:
        res = json.loads(p.stdout or "")["resources"] if p.returncode == 0 else {}
    except (ValueError, KeyError, TypeError):
        res = {}
    g = guard_for(env)
    for r in RESOURCES:
        if isinstance(res.get(r), dict) and {"remaining", "limit", "reset"} <= set(res[r]):
            g.record_budget(r, res[r]["remaining"], res[r]["limit"], res[r]["reset"])
    return res


def trip_from_answer(resource, status, headers, text, env=None):
    """A limit answer: block until GitHub's reset (primary), Retry-After, or the secondary schedule. Returns Limited."""
    g, now = guard_for(env), time.time()
    reason = (text or "").strip().splitlines()[-1:] or [""]
    resource = headers.get("x-ratelimit-resource") or resource
    if headers.get("x-ratelimit-remaining") == "0" and headers.get("x-ratelimit-reset", "").isdigit():
        r = resource or "core"
        return Limited(r, g.trip(r, "primary", int(headers["x-ratelimit-reset"]), reason[0]), "primary", reason[0])
    retry_until = _retry_after_until(headers.get("retry-after"), now)
    if retry_until is not None:
        targets = [resource] if resource in RESOURCES else list(RESOURCES)
        ends = [g.trip(r, "secondary", retry_until, reason[0]) for r in targets]
        return Limited(targets[0], max(ends), "secondary", reason[0])
    budget = rate_limit(env, account=getattr(g, "login", None))  # subcommands print no headers: /rate_limit is free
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


def _retry_after_until(value, now):
    if not value:
        return None
    try:
        return now + max(0, int(value))
    except (TypeError, ValueError):
        try:
            date = parsedate_to_datetime(str(value))
            return max(now, date.timestamp())
        except (TypeError, ValueError, OverflowError):
            return None


def run(args, env=None, cwd=None, check=False, timeout=300, input=None):
    """Run `gh <args>`. While the account's budget for this command is blocked, gh is not started: check=True raises
    Limited, check=False returns a CompletedProcess with return code 75. A limit answer trips the guard and is
    reported the same way. Other failures: check=True raises GitHubError with a scrubbed message."""
    argv = [gh_bin(), *map(str, args)]
    resource = resource_of(args)
    guard = guard_for(env)
    account = getattr(guard, "login", None)
    try:
        with _graphql_lock(account or "unknown") if resource == "graphql" else nullcontext():
            guard.check(resource)
            p = _invoke(argv, env=env, cwd=cwd, timeout=timeout, input=input, account=account)
            status, headers, _ = _parse_include(p.stdout) if "-i" in args or "--include" in args else (None, {}, "")
            text = (p.stderr or "") + "\n" + (p.stdout or "")[-2000:]
            if p.returncode and status != 304 and _limit_answer(status, headers, text):
                lim = trip_from_answer(resource, status, headers, text, env)
                if check:
                    raise lim
                return subprocess.CompletedProcess(argv, EX_LIMITED, p.stdout, str(lim))
            guard.observe(resource, status if status else (200 if p.returncode == 0 else None), headers)
    except Limited as lim:
        if check:
            raise
        return subprocess.CompletedProcess(argv, EX_LIMITED, "", str(lim))
    if check and p.returncode:
        msg = f"{' '.join(map(str, argv[:5]))}: {scrub(p.stderr or p.stdout)[-300:]}"
        raise (NotFound if status == 404 or "(HTTP 404)" in (p.stderr or "") else GitHubError)(msg, status)
    return p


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
        private_dir(self.cache.parent)
        private_dir(self.cache)
        write_json_atomic(self._file(key), entry)

    @contextmanager
    def _key_lock(self, key):
        if self.dry:
            yield
            return
        private_dir(self.cache.parent)
        with _locked(self.cache / ("." + hashlib.sha256(key.encode()).hexdigest()[:16] + ".lock")):
            yield

    # -- reads --

    def get(self, path, max_age=15, project=None, stale=None):
        """GET `path` (a REST path under the API root). An answer younger than max_age is returned without a request;
        otherwise the request carries the stored ETag and a 304 returns the stored body at no rate-limit cost.
        project(body) keeps only what callers read; stale(body) forces a re-read (e.g. mergeable_state unknown)."""
        return self._get(path, max_age, project, stale)["body"]

    def _get(self, path, max_age, project, stale):
        key = path + "#" + _shape_id(project)  # one key per shape: a changed projection never serves an old shape
        entry = self._load(key)
        if entry and "body" in entry and time.time() - entry.get("fetched", 0) < max_age \
                and not (stale and stale(entry["body"])):
            return entry
        with self._key_lock(key):
            entry = self._load(key)
            if entry and "body" in entry and time.time() - entry.get("fetched", 0) < max_age \
                    and not (stale and stale(entry["body"])):
                return entry
            args = ["api", "-i", path]
            if entry and entry.get("etag") and "body" in entry:
                args[2:2] = ["-H", f"If-None-Match: {entry['etag']}"]
            p = run(args, env=self.env)
            if p.returncode == EX_LIMITED:
                g = guard_for(self.env)
                g.check("core")  # raises Limited with the block's end
                raise Limited("core", time.time() + MIN_BLOCK)
            status, headers, body = _parse_include(p.stdout)
            if status == 304 and entry and "body" in entry:
                entry["fetched"] = time.time()
                self._store(key, entry)
                return entry
            if status == 200:
                data = json.loads(body or "null")
                entry = {"etag": headers.get("etag", ""), "fetched": time.time(), "link": headers.get("link", ""),
                         "body": project(data) if project else data}
                self._store(key, entry)
                return entry
            msg = f"GET {path}: HTTP {status}: {scrub(p.stderr or body)[-300:]}"
            raise (NotFound if status == 404 else GitHubError)(msg, status)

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
        reviewDecision and (unless merge_state) mergeStateStatus from pr_links() (GraphQL, open PRs, up to 10 min old)."""
        rows = self.get_pages(f"repos/{self.repo}/pulls?state={state}&per_page=100", max_pages, max_age,
                              project=self._pr_page, limit=limit)
        out = [self._shape(it) for it in rows]
        link_map = (self.pr_links(max_age=0, allow_stale=False) if fresh_links else self.pr_links()) if links else {}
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
                                    "started_at": c.get("started_at"), "html_url": c.get("html_url"),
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
                "conclusion": _upper(c["conclusion"]), "startedAt": c["started_at"], "detailsUrl": c["html_url"],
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
        entry = self._load(key)
        if entry and "body" in entry and time.time() - entry.get("fetched", 0) < max_age:
            return {int(k): v for k, v in entry["body"].items()}
        owner, name = self.repo.split("/", 1)
        out, after = {}, None
        try:
            for _ in range(20):
                args = ["api", "graphql", "-f", f"query={self.LINKS_QUERY}", "-f", f"owner={owner}", "-f",
                        f"name={name}"] + (["-f", f"after={after}"] if after else [])
                p = run(args, env=self.env, check=True)
                conn = json.loads(p.stdout)["data"]["repository"]["pullRequests"]
                for node in conn["nodes"]:
                    out[node["number"]] = {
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
        except Limited:
            if allow_stale and entry and "body" in entry:
                return {int(k): v for k, v in entry["body"].items()}
            raise
        self._store(key, {"fetched": time.time(), "body": {str(k): v for k, v in out.items()}})
        return out
