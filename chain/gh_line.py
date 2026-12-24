"""One line for every GitHub call of this host (#731, spec docs/specs/github-gateway/SPEC.md).

A call asks for a turn, gets it when every limit GitHub documents has room, and reports how long it ran. The line is one
SQLite file per account next to the guard's files, so all processes share it, a crash loses nothing, and there is no
service that could be down. chain/github.py is the only caller; bin/gh-stand-in goes through it (#743).
"""
from __future__ import annotations

import fcntl
import math
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

# [tuning] settings: name: (default, lowest, highest, unit, help). The number is written here only.
SETTINGS = {
    "gh_host_share": (0.45, 0.01, 1.0, "part", "part of the account's limits this host may use; keep the sum of all hosts under 1"),
    "gh_limit_concurrent": (100, 1, 10000, "calls", "GitHub's limit: calls at once"),
    "gh_limit_rest_points": (900, 1, 100000, "points", "GitHub's limit: REST points a minute"),
    "gh_limit_graphql_points": (2000, 1, 100000, "points", "GitHub's limit: GraphQL points a minute"),
    "gh_limit_run_seconds": (90.0, 0.1, 10000, "seconds", "GitHub's limit: CPU time a minute, estimated from run time less the start"),
    "gh_limit_graphql_run_seconds": (60.0, 0.1, 10000, "seconds", "GitHub's limit: the part of that for GraphQL"),
    "gh_limit_content_minute": (80, 1, 100000, "calls", "GitHub's limit: calls that create content, a minute"),
    "gh_limit_content_hour": (500, 1, 100000, "calls", "GitHub's limit: calls that create content, an hour"),
    "gh_limit_graphql_hour": (5000, 1, 1000000, "points", "GitHub's limit: GraphQL points an hour; gh shows no counter for them, so the line counts"),
    "gh_minute_seconds": (60.0, 0.5, 3600, "seconds", "length of GitHub's minute window"),
    "gh_hour_seconds": (3600.0, 1, 86400, "seconds", "length of GitHub's hour window"),
    "gh_points_read": (1, 0, 100, "points", "cost of a read"),
    "gh_points_write": (5, 0, 100, "points", "cost of a write"),
    "gh_points_lookup": (2, 0, 100, "points", "extra cost of a gh command that looks things up before it writes"),
    "gh_parallel": (10, 1, 1000, "calls", "calls this host runs at once"),
    "gh_write_gap_seconds": (1.0, 0, 60, "seconds", "pause between two writes"),
    "gh_normal_part": (0.85, 0.01, 1.0, "part", "part of the host's share the chain's normal work may fill"),
    "gh_background_part": (0.6, 0.01, 1.0, "part", "part of the host's share background reads may fill"),
    "gh_normal_quota_floor": (0.03, 0, 1.0, "part", "hourly quota kept back from normal work"),
    "gh_background_quota_floor": (0.1, 0, 1.0, "part", "hourly quota kept back from background reads"),
    "gh_expected_seconds": (0.5, 0, 60, "seconds", "run time assumed for a call that has not ended"),
    "gh_run_seconds_least": (0.1, 0, 60, "seconds", "least run time counted for one call"),
    "gh_run_seconds_most": (5.0, 0.01, 600, "seconds", "most run time counted for one call; a long download uses little CPU"),
    "gh_start_window_seconds": (600, 1, 86400, "seconds", "how far back free calls tell how long a call takes before GitHub works on it"),
    "gh_poll_seconds": (0.25, 0.01, 60, "seconds", "how often a call in line looks again"),
    "gh_line_stale_seconds": (30.0, 1, 3600, "seconds", "a place in line not renewed for this long is dropped"),
    "gh_lock_seconds": (60.0, 0.01, 3600, "seconds", "longest wait for a file the processes share; then the call fails"),
    "gh_same_read_wait_seconds": (5.0, 0, 3600, "seconds", "how long a read waits for a process that makes the same one; then it gets in line itself"),
    "gh_shared_read_seconds": (60.0, 0, 3600, "seconds", "how old lists and claims may be while a pass looks for work; what it finds is decided on fresh ones"),
    "gh_wait_max_seconds": (3600, 0, 86400, "seconds", "longest wait for a turn or for a GitHub block to end"),
    "gh_board_wait_max_seconds": (20, 0, 3600, "seconds", "the same for the board and for a gh typed at a terminal, where a person waits"),
    "gh_heartbeat_wait_max_seconds": (30, 0, 3600, "seconds", "the same for the note a claim's heartbeat posts; it must not delay the next renewal"),
    "gh_block_min_seconds": (60, 0.1, 3600, "seconds", "shortest pause after GitHub says stop"),
    "gh_block_first_seconds": (60, 0.1, 3600, "seconds", "first pause when GitHub names no time; it doubles"),
    "gh_block_max_seconds": (900, 0.1, 86400, "seconds", "longest such pause"),
}
FIRST, NORMAL, BACKGROUND = 0, 1, 2  # who goes first: landing and people, the chain's work, background reads
READS = {"list", "view", "status", "diff", "checks", "download", "watch", "clone", "checkout"}
FIELDS = {"-f", "-F", "--field", "--raw-field", "--input"}  # gh api sends a POST when one of these is given
# Writes that GitHub's API description does not mark as notifying people, so they are not content: labels, edits, branches.
QUIET = {"edit", "close", "reopen", "ready", "lock", "unlock", "pin", "unpin", "delete", "rerun", "cancel", "update-branch"}
QUIET_PATH = re.compile(r"/(?:labels|assignees|reactions|git/refs)(?:[/?]|$)|/update-branch$")


def setting(name):
    """One setting's value, read where it is used. A program that has not loaded the configuration loads it here, so no
    program runs on the stock values by accident; they hold only when there is no usable configuration."""
    try:
        import config
        return config.ensure_standalone().tuning.get(name, SETTINGS[name][0])
    except (ImportError, OSError, ValueError, KeyError, AttributeError, RuntimeError, SystemExit):
        return SETTINGS[name][0]


@dataclass(frozen=True)
class Call:
    resource: str  # "core", "graphql", or "" when the command may spend either
    points: int
    quota: int  # GraphQL points of the hourly quota
    write: int
    content: int
    rank: int
    caller: str
    seconds: float  # the longest it may run: its slot is free again after that, also when nobody noted its end


def is_write(args) -> bool:
    a = [str(x) for x in args]
    if a[:1] != ["api"]:
        return len(a) > 1 and a[1] not in READS and a[0] not in ("auth", "search", "browse")
    if "graphql" in a:
        return any(re.match(r"(?:query=)?\s*mutation\b", x) for x in a)
    return _method(a) not in ("GET", "HEAD")


def _method(a) -> str:
    """The HTTP method of a `gh api` command."""
    for i, x in enumerate(a):
        if x in ("-X", "--method") and i + 1 < len(a):
            return a[i + 1].upper()
        if x.startswith(("--method=", "-X")):
            return x.removeprefix("--method=").removeprefix("-X").upper()
    return "POST" if any(x.split("=")[0] in FIELDS for x in a) else "GET"


def is_content(args) -> bool:
    """Whether this write counts against GitHub's limits on creating content: the ones its API description marks as
    notifying people, and every write that is not known."""
    a = [str(x) for x in args]
    if a[:1] == ["api"]:
        path = next((x for x in a if re.match(r"/?repos/", x)), "")
        return "graphql" in a or not (_method(a) == "PATCH" or QUIET_PATH.search(path))
    return a[0] != "label" and (a[1] not in QUIET or any(x.split("=")[0] in ("--comment", "-c", "--add-reviewer") for x in a))


def describe(args, resource, program, command="", seconds=300) -> Call:
    """What a gh command costs and who goes first."""
    a, write = [str(x) for x in args], is_write(args)
    free = a[:2] == ["api", "rate_limit"]
    points = 0 if free else setting("gh_points_write") if write else setting("gh_points_read")
    lookup = setting("gh_points_lookup")
    if write and a[:1] != ["api"]:
        points += lookup
    if program in ("land_pr.py", "fold.py") or tuple(a[:2]) in (("pr", "merge"), ("pr", "ready"), ("pr", "review")) \
            or (write and program == "pr-chain-board"):
        rank = FIRST
    elif not write and (command in ("auto", "resume", "pick", "doctor") or program in ("pr-chain-loop", "worktree-janitor")):
        rank = BACKGROUND
    else:
        rank = NORMAL
    kind = "api graphql" if resource == "graphql" and a[:1] == ["api"] else " ".join(a[:1] if a[:1] == ["api"] else a[:2])
    quota = 0 if free else {"core": 0, "graphql": 1}.get(resource, 1 + lookup)
    return Call("free" if free else resource or "", points, quota, int(write),
                int(write and is_content(a)), rank, f"{program} {command} {kind}".replace("  ", " "), seconds)


def patience(program) -> float:
    return setting("gh_board_wait_max_seconds" if program in ("pr-chain-board", "gh") else "gh_wait_max_seconds")


def _until(rows, new, limit, window, now) -> float:
    """Seconds until `new` more fits under `limit`. rows: (time, amount), oldest first. An empty window always has room;
    more than one window's worth (those ahead in line) waits the further windows too."""
    total, wait = sum(amount for _, amount in rows), 0.0
    windows = max(0, math.ceil(new / limit) - 1) if rows else 0
    new -= windows * limit
    for at, amount in rows:
        if total + new <= limit:
            break
        total, wait = total - amount, at + window - now
    return max(wait, 0.0) + windows * window


def _system_clock() -> float:
    """The host's own clock: every process of the line must read the same one, also a program that replaced time.time."""
    return time.clock_gettime(time.CLOCK_REALTIME)


def _alive(pid) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True


VERSION = 2
_TABLES = (
    ("CREATE TABLE IF NOT EXISTS calls(id INTEGER PRIMARY KEY, pid INT, resource TEXT, caller TEXT, points INT, quota INT, "
     "wrote INT, content INT, started REAL, until REAL, ended REAL, waited REAL, refused INT DEFAULT 0)"),
    "CREATE INDEX IF NOT EXISTS calls_started ON calls(started)",
    "CREATE INDEX IF NOT EXISTS calls_running ON calls(pid) WHERE ended IS NULL",
    ("CREATE TABLE IF NOT EXISTS waiting(id INTEGER PRIMARY KEY AUTOINCREMENT, call_rank INT, wrote INT, content INT, "
     "since REAL, seen REAL, ready_at REAL)"),
    "CREATE TABLE IF NOT EXISTS free(at REAL, seconds REAL)",
    # GitHub's own counter, as the answer of a call showed it, and the typed calls that went out without a turn (#743)
    "CREATE TABLE IF NOT EXISTS seen(call INTEGER PRIMARY KEY, used INT, reset INT, free INT)",
    "CREATE TABLE IF NOT EXISTS around(at REAL, caller TEXT, resource TEXT)",
    f"PRAGMA user_version = {VERSION}",  # the last one: a file that says so has them all
)


class Line:
    """The line of one account on this host."""

    def __init__(self, login, root, clock=_system_clock, sleep=time.sleep, lock_seconds=None):
        self.path = Path(root) / (re.sub(r"[^A-Za-z0-9_.-]", "_", str(login))[:120] + ".line.db")
        self.clock, self.sleep, self._db = clock, sleep, None
        self.lock_seconds = setting("gh_lock_seconds") if lock_seconds is None else lock_seconds
        self._held_children = {}

    def close(self):
        for fd in self._held_children.values():
            os.close(fd)
        self._held_children.clear()
        if self._db is not None:
            self._db.close()
            self._db = None

    def _child_lock_path(self, ticket):
        return self.path.with_name(f"{self.path.name}.{ticket}.child")

    def child_fd(self, ticket):
        """The child must inherit this lock before it can outlive its caller."""
        return self._held_children.get(ticket)

    def _child_running(self, ticket):
        """Whether a child holds the lock inherited before exec; an unknown pid alone cannot prove that it is gone."""
        path = self._child_lock_path(ticket)
        try:
            fd = os.open(path, os.O_RDWR)
        except FileNotFoundError:
            return False
        locked = False
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except BlockingIOError:
                return True
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            return False
        finally:
            if locked:
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def open(self):
        """The line's file, ready to use. An OSError or sqlite3.Error when it is not."""
        if self._db is not None:
            return self._db
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Only SQLite opens this file: closing any other descriptor of it drops the locks of every line in this program (#742).
        db = sqlite3.connect(self.path, timeout=self.lock_seconds, isolation_level=None)
        try:
            db.execute("PRAGMA synchronous=NORMAL")
            if db.execute("PRAGMA user_version").fetchone()[0] < VERSION:
                self._make(db)
        except BaseException:
            db.close()
            raise
        self._db = db
        return db

    def _make(self, db):
        """The tables, made by whoever comes first while the others wait. All in one step: nobody ever meets half of them."""
        os.chmod(self.path, 0o600)  # private, and SQLite gives its side files the same mode
        last = time.monotonic() + self.lock_seconds
        while True:
            try:
                db.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError as exc:  # SQLite does not wait when two programs change this at the same moment
                if exc.sqlite_errorcode & 255 != sqlite3.SQLITE_BUSY or time.monotonic() > last:
                    raise
                time.sleep(setting("gh_poll_seconds"))
        db.execute("BEGIN IMMEDIATE")
        for statement in _TABLES:
            db.execute(statement)
        db.execute("COMMIT")

    def _do(self, work):
        """work(db) inside one write transaction."""
        db = self.open()
        try:
            db.execute("BEGIN IMMEDIATE")
            out = work(db)
            db.execute("COMMIT")
            return out
        except BaseException:
            self.close()  # ends the transaction in whatever state it is, so a failed write never locks the others out
            raise

    def ask(self, call, me=None):
        """(place, ticket, wait): a ticket when the call may go now, else its place in line and when to ask again."""
        return self._do(lambda db: self._ask(db, call, me, self.clock()))

    def _ask(self, db, call, me, now):
        db.execute("UPDATE calls SET until = until - started + ?, started = ?, ended = min(ended, ?) WHERE started > ?",
                   (now,) * 4)  # written while the clock ran ahead
        for ticket_id, pid, until in db.execute("SELECT id, pid, until FROM calls WHERE ended IS NULL").fetchall():
            # pid > 0: the gh child, or the caller before it starts one. A living child keeps its slot past the timeout, for
            # an hour at most: the system may have given its number to another process. pid < 0: the child is not known yet;
            # its inherited lock shows whether it can still be running. With pid = 0 the call ends at its timeout.
            if until <= now - setting("gh_hour_seconds") or (not _alive(pid) if pid > 0 else pid < 0 and until <= now):
                if self._child_running(ticket_id):
                    continue
                db.execute("UPDATE calls SET pid = 0 WHERE id = ? AND ended IS NULL", (ticket_id,))
        db.execute("UPDATE calls SET ended = until WHERE ended IS NULL AND pid = 0 AND until <= ?", (now,))
        db.execute("DELETE FROM calls WHERE ended IS NOT NULL AND ended < ? AND started < ?",
                   (now - setting("gh_hour_seconds"),) * 2)
        db.execute("DELETE FROM seen WHERE call NOT IN (SELECT id FROM calls)")
        stale = setting("gh_line_stale_seconds")
        db.execute("DELETE FROM waiting WHERE (seen < ? OR seen > ?) AND id != ?", (now - stale, now + stale, me or 0))
        mine = me or 1 << 62
        ahead = "id != ? AND (call_rank < ? OR (call_rank = ? AND id < ?))"
        who = (mine, call.rank, call.rank, mine)
        writes, content = db.execute(f"SELECT TOTAL(wrote), TOTAL(content) FROM waiting WHERE {ahead}", who).fetchone()
        wait = self._room(db, call, writes, content, now)
        ready = db.execute(f"SELECT COUNT(*) FROM waiting WHERE ready_at <= ? AND {ahead}", (now, *who)).fetchone()[0]
        since = now
        if me:
            row = db.execute("SELECT since FROM waiting WHERE id = ?", (me,)).fetchone()
            since = row[0] if row else now
        if wait <= 0 and not ready:
            db.execute("DELETE FROM waiting WHERE id = ?", (mine,))
            ticket = db.execute(
                "INSERT INTO calls(pid, resource, caller, points, quota, wrote, content, started, until, waited) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)", (os.getpid(), call.resource, call.caller, call.points, call.quota, call.write,
                                                 call.content, now, now + call.seconds, max(0.0, now - since))).lastrowid
            return me, ticket, 0.0
        me = db.execute("INSERT OR REPLACE INTO waiting(id, call_rank, wrote, content, since, seen, ready_at) "
                        "VALUES (?,?,?,?,?,?,?)", (me, call.rank, call.write, call.content, since, now, now + wait)).lastrowid
        return me, None, max(wait, setting("gh_poll_seconds") * min(ready, 8))

    def _room(self, db, call, writes_ahead, content_ahead, now) -> float:
        """Seconds until every limit has room for this call; 0 when it has now."""
        minute, hour = setting("gh_minute_seconds"), setting("gh_hour_seconds")
        own = (1.0, setting("gh_normal_part"), setting("gh_background_part"))[call.rank]
        part = setting("gh_host_share") * own
        expected, most = setting("gh_expected_seconds"), setting("gh_run_seconds_most")
        if call.resource in ("", "core") and call.points > setting("gh_limit_rest_points") * part:
            return math.inf
        if call.resource in ("", "graphql") and call.points > setting("gh_limit_graphql_points") * part:
            return math.inf
        if expected > setting("gh_limit_run_seconds") * part:
            return math.inf
        if call.resource in ("", "graphql") and expected > setting("gh_limit_graphql_run_seconds") * part:
            return math.inf
        if call.quota > setting("gh_limit_graphql_hour") * part:
            return math.inf
        if call.content and call.content > min(setting("gh_limit_content_minute"), setting("gh_limit_content_hour")) * part:
            return math.inf
        rows = db.execute("SELECT started, ended, resource, points, content FROM calls WHERE started > ? OR ended IS NULL "
                          "OR ended > ? ORDER BY started", (now - minute, now - minute)).fetchall()
        waits = [0.0]
        running = sum(1 for r in rows if r[1] is None)
        if running >= max(1, int(min(setting("gh_parallel") * own, setting("gh_limit_concurrent") * part))):
            waits.append(setting("gh_poll_seconds"))
        free = [s for s, in db.execute("SELECT seconds FROM free WHERE at > ? ORDER BY seconds",
                                       (now - setting("gh_start_window_seconds"),))]
        start, least = free[(len(free) - 1) // 2] if free else 0.0, setting("gh_run_seconds_least")
        spent = [(e or now, min(max((e or now) - s - start, least if e else expected), most), r) for s, e, r, _, _ in rows]
        spent.sort(key=lambda x: x[0])
        for resource, points, seconds in (("core", "gh_limit_rest_points", None),
                                          ("graphql", "gh_limit_graphql_points", "gh_limit_graphql_run_seconds")):
            if call.resource not in ("", resource):
                continue
            waits.append(_until([(s, p) for s, _, r, p, _ in rows if r in ("", resource)], call.points,
                                setting(points) * part, minute, now))
            if seconds:
                waits.append(_until([(at, n) for at, n, r in spent if r in ("", resource)], expected,
                                    setting(seconds) * part, minute, now))
        waits.append(_until([(at, n) for at, n, _ in spent], expected, setting("gh_limit_run_seconds") * part, minute, now))
        most_quota = setting("gh_limit_graphql_hour") * part
        if call.quota and call.quota + db.execute("SELECT TOTAL(quota) FROM calls WHERE started > ?", (now - hour,)).fetchone()[0] > most_quota:
            waits.append(_until(db.execute("SELECT started, quota FROM calls WHERE quota > 0 AND started > ? ORDER BY started",
                                           (now - hour,)).fetchall(), call.quota, most_quota, hour, now))
        if call.write and (last := db.execute("SELECT MAX(started) FROM calls WHERE wrote = 1").fetchone()[0]):
            waits.append(last + setting("gh_write_gap_seconds") * (1 + writes_ahead) - now)
        if call.content:
            made = [(s, 1) for s, in db.execute("SELECT started FROM calls WHERE content = 1 AND started > ? ORDER BY started",
                                                (now - hour,))]
            new = 1 + content_ahead
            waits.append(_until([m for m in made if m[0] > now - minute], new,
                                setting("gh_limit_content_minute") * part, minute, now))
            waits.append(_until(made, new, setting("gh_limit_content_hour") * part, hour, now))
        return max(waits)

    def take(self, call, deadline):
        """Wait for a turn and return its ticket; None when none came before the deadline."""
        me = None
        while True:
            me, ticket, wait = self.ask(call, me)
            if ticket is not None:
                return ticket
            left = deadline - self.clock()
            if left <= 0:
                self._do(lambda db, place=me: db.execute("DELETE FROM waiting WHERE id = ?", (place,)))
                return None
            self.sleep(max(0.005, min(wait, left, setting("gh_line_stale_seconds") / 3)))

    def done(self, ticket, refused=False, status=None, headers=None):
        """The call is over. When its answer showed GitHub's counter of REST requests, keep that too: see _gap()."""
        used, reset = ((headers or {}).get("x-ratelimit-" + name, "") for name in ("used", "reset"))

        def note(db):
            db.execute("UPDATE calls SET ended = ?, refused = ? WHERE id = ? AND ended IS NULL", (self.clock(), int(refused), ticket))
            if used.isdigit() and reset.isdigit() and headers.get("x-ratelimit-resource") == "core":
                db.execute("INSERT OR REPLACE INTO seen VALUES (?, ?, ?, ?)", (ticket, int(used), int(reset), status == 304))
        self._do(note)

    def around(self, call):
        """This call goes out without a turn."""
        now = self.clock()

        def note(db):
            db.execute("DELETE FROM around WHERE at < ?", (now - setting("gh_hour_seconds"),))
            db.execute("INSERT INTO around VALUES (?, ?, ?)", (now, call.caller, call.resource))
        self._do(note)

    def free(self, seconds):
        """A call that costs GitHub nothing ran this long: so long every call takes on this host before GitHub works on it.
        GitHub limits the time it works, so the line takes this off the run time of the others."""
        now = self.clock()

        def note(db):
            db.execute("DELETE FROM free WHERE at < ? OR at > ?", (now - setting("gh_start_window_seconds"), now))
            db.execute("INSERT INTO free VALUES (?, ?)", (now, seconds))
        self._do(note)

    def give_back(self, ticket):
        """The call never started: GitHub said stop while it waited."""
        self._do(lambda db: db.execute("DELETE FROM calls WHERE id = ?", (ticket,)))

    def set_owner(self, ticket, pid):
        if pid < 0:
            path = self._child_lock_path(ticket)
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except BaseException:
                os.close(fd)
                raise
            self._held_children[ticket] = fd
        try:
            self._do(lambda db: db.execute("UPDATE calls SET pid = ? WHERE id = ?", (pid, ticket)))
        except BaseException:
            if pid < 0:
                os.close(self._held_children.pop(ticket))
            raise
        if pid >= 0 and (fd := self._held_children.pop(ticket, None)) is not None:
            os.close(fd)

    @staticmethod
    def _gap(db, since):
        """(requests, start): how many REST requests GitHub counted that this line did not, between the first and the last time
        an answer showed GitHub's counter in its present hour. Never too many because of calls that overlap: each one counts as
        the line's. A call of the line that sends several requests is one call here, so the rest of them shows as a gap."""
        looks = db.execute("SELECT used, started, ended, id FROM seen JOIN calls ON id = call WHERE started > ? AND ended IS NOT NULL "
                           "AND reset > (SELECT MAX(reset) FROM seen) - 60 ORDER BY used, ended", (since,)).fetchall()
        if not looks:
            return 0, since
        (before, start, _, first), (after, _, end, _) = looks[0], looks[-1]
        ours = db.execute("SELECT COUNT(*) FROM calls LEFT JOIN seen ON call = id WHERE id != ? AND resource IN ('core', '') "
                          "AND started <= ? AND (ended IS NULL OR ended > ?) AND NOT COALESCE(free, 0)", (first, end, start)).fetchone()[0]
        return max(0, after - before - ours), start

    def report(self):
        """The last hour of this line: counts, the longest wait and the busiest callers. {} when there is no line yet."""
        if not self.path.exists():
            return {}
        since = self.clock() - setting("gh_hour_seconds")

        def read(db):
            calls, content, refused, waited, running = db.execute(
                "SELECT COUNT(*), TOTAL(content), TOTAL(refused), MAX(waited), COUNT(*) - COUNT(ended) FROM calls "
                "WHERE started > ? OR ended IS NULL", (since,)).fetchone()
            top = db.execute("SELECT caller, COUNT(*) FROM calls WHERE started > ? GROUP BY caller ORDER BY 2 DESC LIMIT 3",
                             (since,)).fetchall()
            agents = db.execute("SELECT caller, COUNT(*) FROM calls WHERE started > ? AND caller LIKE 'agent:%' GROUP BY caller "
                                "ORDER BY caller", (since,)).fetchall()
            gap, start = self._gap(db, since)
            around = db.execute("SELECT caller, COUNT(*) FROM around WHERE at > ? GROUP BY caller ORDER BY 2 DESC", (since,)).fetchall()
            known = db.execute("SELECT COUNT(*) FROM around WHERE at > ? AND resource IN ('core', '')", (start,)).fetchone()[0]
            return {"gap": gap, "gap_since": start, "around": around, "unknown": max(0, gap - known),
                    "calls": calls, "content": int(content), "refused": int(refused), "waited": waited or 0.0,
                    "running": running, "waiting": db.execute("SELECT COUNT(*) FROM waiting").fetchone()[0], "top": top,
                    "agents": agents}
        try:
            return self._do(read)
        finally:
            self.close()


def note_the_end(path, ticket, pid):
    """Wait until the process that started this one is gone, and close its call (github.turn_for_typed, #743)."""
    while os.getppid() == pid:
        time.sleep(0.05)
    path = Path(path)
    Line(path.name.removesuffix(".line.db"), path.parent, lock_seconds=SETTINGS["gh_lock_seconds"][0]).done(ticket)


if __name__ == "__main__":
    import sys
    note_the_end(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
