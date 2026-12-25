"""#731: every GitHub call of a host waits its turn in one line, so no documented limit is reached and no call is lost.

A fake GitHub listens on localhost and enforces GitHub's documented limits. A minute lasts MINUTE seconds here, so the
same code and the same numbers run in a short time. A fake `gh` passes each command on to it. HOME, the state folder and
the configuration are throwaway folders; the real GitHub is never called."""
import contextlib
import heapq
import importlib
import itertools
import json
import os
import pathlib
import random
import shutil
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
sys.path.insert(0, str(ROOT / "chain" / "tests"))
HOME = pathlib.Path(tempfile.mkdtemp(prefix="gh731-home-"))
os.environ.update(HOME=str(HOME), PR_CHAIN_STATE_DIR=str(HOME / "state"), GH_TOKEN="ghp_" + "A" * 36)
fixture_config = importlib.import_module("fixture_config")

MINUTE, HOUR = 3.0, 180.0
DOCUMENTED = {"concurrent": 100, "rest": 900, "graphql": 2000, "content_minute": 80, "content_hour": 500}
CPU_PER_SECOND = {"all": 90 / 60, "graphql": 60 / 60}  # seconds of CPU time in each second of real time

GH = """#!{python} -IS
import json, os, socket, sys
a = sys.argv[1:]
if a[:2] == ["auth", "token"]: print("ghp_" + "A" * 36); sys.exit()
if a[:2] == ["api", "user"]: print("chainbot"); sys.exit()
if a[:2] == ["api", "rate_limit"]:
    row = dict(remaining=4000, limit=5000, reset=4102444800)
    print(json.dumps(dict(resources=dict(core=row, graphql=row)))); sys.exit()
s = socket.create_connection(("127.0.0.1", int(os.environ["FAKE_GITHUB"])))
f = s.makefile("rw"); f.write(json.dumps(a) + "\\n"); f.flush(); answer = json.loads(f.readline())
sys.stdout.write(answer["out"]); sys.stderr.write(answer["err"]); sys.exit(answer["rc"])
"""

LOOP = """
import json, os, sys, threading
sys.path.insert(0, sys.argv[1]); import config, github
config.configure_standalone(); loop, prs, codes = sys.argv[2], int(sys.argv[3]), []
def start(n):
    for args in (["pr", "view", n, "--json", "labels"], ["issue", "comment", n, "--body", f"{loop}-{n}-comment"],
                 ["pr", "edit", n, "--add-label", f"{loop}-{n}-label"]):
        codes.append(github.run(args).returncode)
threads = [threading.Thread(target=start, args=(str(i),)) for i in range(prs)]
[t.start() for t in threads]; [t.join() for t in threads]; print(json.dumps(codes))
"""


class FakeGitHub(socketserver.ThreadingTCPServer):
    """Refuses every call that is over a documented limit when it arrives, like GitHub's secondary limits."""
    allow_reuse_address = daemon_threads = True
    request_queue_size = 256

    def __init__(self, refuse_first=0, work=0.02):
        super().__init__(("127.0.0.1", 0), Handler)
        self.lock, self.rows, self.running, self.done = threading.Lock(), [], 0, []
        self.refused, self.peak, self.refuse_first, self.work, self.refused_at = [], {}, refuse_first, work, []
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def admit(self, args):
        now, write, content = time.monotonic(), args[1] not in ("view", "list"), args[1] == "comment"  # a label is no content
        with self.lock:
            points = 5 if write else 1
            self.rows = [r for r in self.rows if r["at"] > now - HOUR]
            minute = [r for r in self.rows if r["at"] > now - MINUTE]
            seen = {"concurrent": self.running + 1, "graphql": points + sum(r["points"] for r in minute),
                    "content_minute": content + sum(r["content"] for r in minute),
                    "content_hour": content + sum(r["content"] for r in self.rows)}
            cpu = sum(r["cpu"] for r in minute)
            for k, v in seen.items():
                self.peak[k] = max(self.peak.get(k, 0), v)
            over = [k for k, v in seen.items() if v > DOCUMENTED[k]] + ["cpu"] * (cpu > CPU_PER_SECOND["graphql"] * MINUTE)
            if self.refuse_first:
                self.refuse_first -= 1
                over = ["told to"]
            if over:
                self.refused.append(over)
                self.refused_at.append(now)
                return None
            row = {"at": now, "points": points, "write": write, "content": content, "cpu": self.work}
            self.rows.append(row)
            self.running += 1
            return row


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        args = json.loads(self.rfile.readline())
        row = self.server.admit(args)
        answer = {"rc": 1, "out": "", "err": "HTTP 403: You have exceeded a secondary rate limit. Please wait.\n"}
        if row:
            time.sleep(self.server.work)
            with self.server.lock:
                self.server.running -= 1
                self.server.done.append(args[-1] if row["write"] else "read")
            answer = {"rc": 0, "out": "{}", "err": ""}
        self.wfile.write((json.dumps(answer) + "\n").encode())


def environment(server, **tuning):
    home = pathlib.Path(tempfile.mkdtemp(prefix="gh731-run-"))
    gh = home / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(GH.format(python=sys.executable))
    gh.chmod(0o755)
    settings = json.loads((ROOT / "chain/tests/test-settings.json").read_text())
    settings["tuning"] = {"gh_minute_seconds": MINUTE, "gh_hour_seconds": HOUR, "gh_host_share": 0.8, "gh_parallel": 8,
                          "gh_limit_run_seconds": 90 * MINUTE / 60, "gh_limit_graphql_run_seconds": 60 * MINUTE / 60,
                          "gh_expected_seconds": 0.03, "gh_run_seconds_most": 0.03, "gh_write_gap_seconds": 0, "gh_poll_seconds": 0.05,
                          "gh_wait_max_seconds": 120, **tuning}
    return dict(os.environ, HOME=str(home), PATH=f"{gh.parent}{os.pathsep}{os.environ['PATH']}",
                PR_CHAIN_STATE_DIR=str(home / "state"), PR_CHAIN_CONFIG=fixture_config.make(settings),
                FAKE_GITHUB=str(server.server_address[1]))


def run_loops(env, loops, prs):
    started = [subprocess.Popen([sys.executable, "-B", "-c", LOOP, str(ROOT / "chain"), f"loop{i}", str(prs)], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(loops)]
    codes = []
    for p in started:
        out, err = p.communicate(timeout=100)
        if p.returncode or "Traceback" in err:  # a thread that fails does not end its loop
            raise AssertionError(err[-2000:])
        codes += json.loads(out.splitlines()[-1])
    return codes


COMMENT, LABELS = ["issue", "comment", "1", "--body", "x"], ["pr", "view", "1", "--json", "labels"]
REST_COMMENT = ["api", "-X", "POST", "repos/o/r/issues/1/comments", "-f", "body=x"]
REFUSED = "HTTP 403: You have exceeded a secondary rate limit. Please wait."


class Gh:
    """Stands for the gh program in this process. `during` runs while a call is out."""

    def __init__(self, during=None, answer=(0, "", "")):
        self.sent, self.during, self.answer = [], during, answer

    def __call__(self, argv, **_kw):
        if argv[1:3] == ["api", "user"]:
            return subprocess.CompletedProcess(argv, 0, "chainbot", "")
        if argv[1:3] == ["api", "rate_limit"]:
            return subprocess.CompletedProcess(argv, 1, "", "")
        self.sent.append(argv[1:])
        if self.during:
            self.during()
        return subprocess.CompletedProcess(argv, *self.answer)


@contextlib.contextmanager
def gateway(gh, **values):
    """The gateway in this process: its own state folder, `gh` as the gh program, and these [tuning] values."""
    import gh_line
    import github
    folder, stock, setting = os.environ["PR_CHAIN_STATE_DIR"], dict(gh_line.SETTINGS), gh_line.setting
    state = pathlib.Path(tempfile.mkdtemp(prefix="gh731-state-")) / "state"
    os.environ["PR_CHAIN_STATE_DIR"] = str(state)
    gh_line.SETTINGS.update({name: (value, *stock.get(name, (0, 0, 0, "", ""))[1:]) for name, value in values.items()})
    gh_line.setting = lambda name: gh_line.SETTINGS[name][0]
    github._LOGIN_MEMO.clear()
    github.set_spawn(gh)
    try:
        yield state
    finally:
        os.environ["PR_CHAIN_STATE_DIR"] = folder
        gh_line.SETTINGS.clear()
        gh_line.SETTINGS.update(stock)
        gh_line.setting = setting
        github.set_spawn(None)


def within(seconds, work):
    """What work() returns or raises; a failure when it still waits after `seconds`."""
    ended = []

    def go():
        try:
            ended.append((work(), None))
        except BaseException as exc:  # noqa: BLE001 - github.Limited is one
            ended.append((None, exc))
    thread = threading.Thread(target=go, daemon=True)
    thread.start()
    thread.join(seconds)
    if not ended:
        raise AssertionError(f"still waiting after {seconds} s")
    if ended[0][1] is not None:
        raise ended[0][1]
    return ended[0][0]


def sql(state, statement):
    db = sqlite3.connect(state / "gh-limit" / "chainbot.line.db")
    db.execute(statement)
    db.commit()
    db.close()


FULL = "CREATE TRIGGER full BEFORE UPDATE ON calls BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END"


def unusable(path):
    """A folder where a file belongs: it can be neither read, written nor replaced, on every system and for every user."""
    if path.is_file():
        path.unlink()
    (path / "x").mkdir(parents=True)


class Storm(unittest.TestCase):
    def test_a_rate_limit_fallback_gets_its_own_line_turn(self):
        import hashlib

        import gh_line
        import github

        token = os.environ["GH_TOKEN"]
        key = hashlib.sha256(token.encode()).hexdigest()[:16]
        response = {"resources": {name: {"remaining": 10, "limit": 100, "reset": 2000000000}
                                   for name in github.RESOURCES}}
        starts = []

        def gh(argv, **_kwargs):
            starts.append(argv[1:])
            if argv[1:3] == ["api", "rate_limit"]:
                return subprocess.CompletedProcess(argv, 0, json.dumps(response), "")
            return subprocess.CompletedProcess(argv, 1, "", "API rate limit exceeded")

        with gateway(gh, gh_wait_max_seconds=0, gh_block_min_seconds=1, gh_block_first_seconds=1,
                     gh_block_max_seconds=1) as state:
            github._LOGIN_MEMO[key] = "chainbot"
            result = github.run(["api", "graphql", "-f", "query=query{x}"])
            self.assertEqual(result.returncode, github.EX_LIMITED)
            self.assertEqual(starts, [["api", "graphql", "-f", "query=query{x}"], ["api", "rate_limit"]])
            line = gh_line.Line("chainbot", state / "gh-limit")
            try:
                report = line.report()
            finally:
                line.close()
        self.assertEqual(report["calls"], 2)
        self.assertEqual(report["refused"], 1)

    def test_five_loops_starting_20_pull_requests_at_once_reach_no_limit(self):
        with FakeGitHub() as github:
            codes = run_loops(environment(github), loops=5, prs=20)
            self.assertEqual(github.refused, [], f"GitHub refused {len(github.refused)} calls; peaks {github.peak}")
            self.assertEqual(codes, [0] * 300)
            writes = [d for d in github.done if d != "read"]
            self.assertEqual((len(writes), len(set(writes)), len(github.done)), (200, 200, 300))  # none lost, none twice

    def test_a_refusal_makes_callers_wait_and_then_finish(self):
        with FakeGitHub(refuse_first=1) as github:
            env = environment(github, gh_parallel=1, gh_block_min_seconds=1, gh_block_first_seconds=1,
                              gh_block_max_seconds=2)
            codes = run_loops(env, loops=3, prs=4)
            self.assertEqual(codes, [0] * 36)
            self.assertEqual(sorted(d for d in github.done if d != "read"),
                             sorted(f"loop{i}-{n}-{w}" for i in range(3) for n in range(4) for w in ("comment", "label")))
            self.assertEqual(len(github.refused), 1)
            first_ok = min(r["at"] for r in github.rows)
            self.assertGreaterEqual(first_ok - github.refused_at[0], 0.9)  # nobody went out during the block

    def test_eight_refusals_at_once_lose_no_call(self):
        with FakeGitHub(refuse_first=8) as github:
            env = environment(github, gh_block_min_seconds=1, gh_block_first_seconds=1, gh_block_max_seconds=2)
            self.assertEqual(run_loops(env, loops=3, prs=4), [0] * 36)
            self.assertEqual(sorted(d for d in github.done if d != "read"),
                             sorted(f"loop{i}-{n}-{w}" for i in range(3) for n in range(4) for w in ("comment", "label")))
            self.assertEqual(len(github.refused), 8)

    def test_one_refusal_is_counted_once(self):
        with FakeGitHub(refuse_first=1) as github:
            env = environment(github, gh_block_min_seconds=1, gh_block_first_seconds=1, gh_block_max_seconds=2)
            code = ("import json, sys; sys.path.insert(0, sys.argv[1]); import config, github; config.configure_standalone(); "
                    "github.run(['pr', 'view', '1', '--json', 'labels'], check=True); "
                    "d = github.guard_for()._read('graphql'); print(json.dumps([d['limited'], d['kind']]))")
            p = subprocess.run([sys.executable, "-B", "-c", code, str(ROOT / "chain")], env=env, capture_output=True, text=True, check=False,
                               timeout=60)
            self.assertEqual((p.returncode, p.stdout.strip()), (0, '[1, "secondary"]'), p.stderr[-800:])


def api(method, path):
    return ["api", "--method", method, f"repos/o/r/{path}", *(["-f", "x=y"] if method == "POST" else [])]


# One minute of a busy host that runs four loops, measured from outside: (gh arguments, calls, seconds each program ran).
# The read that caused #731 is taken out. The tool shows a write only by its path; where a path is read and written, half
# are taken as writes.
MEASURED = (
    (api("GET", "pulls/1"), 29, 1.17), (["api", "graphql", "-f", "query=query{links}"], 8, 2.45),
    (["api", "graphql", "-f", "query=query{dependencies}"], 3, 1.12), (["pr", "view", "1", "--json", "reviewDecision"], 4, 1.04),
    (api("GET", "commits/x/check-runs"), 3, 1.35), (api("GET", "commits/x/status"), 3, 1.0), (api("GET", "git/ref/heads/x"), 5, 0.8),
    (api("GET", "issues/1"), 5, 0.98), (api("GET", "issues/1/comments"), 6, 1.4), (api("GET", "pulls?state=open"), 3, 1.4),
    (api("GET", "issues/1/events"), 2, 1.75), (api("GET", "pulls/1/reviews"), 4, 0.96), (["api", "user"], 4, 0.84),
    (api("GET", "issues/1/labels"), 4, 1.26), (api("GET", "other"), 20, 1.1), (api("POST", "issues/1/labels"), 4, 1.26),
    (api("DELETE", "issues/1/labels/x"), 3, 1.35), (api("POST", "labels"), 3, 0.63), (api("POST", "issues/1/comments"), 3, 1.41),
    (["pr", "edit", "1", "--add-label", "x"], 1, 1.99))


def replay(line, clock, minutes, start=1.0, workers=9):
    """The measured minute, over and over, by workers that make one call after another, as the loops' processes do. Returns
    the speed against the same workers without a line, and the longest wait. `start`: what a call takes that costs GitHub
    nothing; the loops measure it once a minute."""
    import gh_line
    import github
    calls = [(args, seconds) for args, n, seconds in MEASURED for _ in range(n)]
    random.Random(7).shuffle(calls)
    think = (workers * 60 - sum(seconds for _, seconds in calls)) / len(calls)
    source, turn, begin, served, longest = itertools.cycle(calls), itertools.count(), clock[0], 0, 0.0
    events = [(begin + w / 2, next(turn), "call", None) for w in range(workers)] + [(begin, next(turn), "free", None)]
    while events[0][0] < begin + minutes * 60:
        clock[0], _, kind, x = heapq.heappop(events)
        after = None
        if kind == "free":
            line.free(start)
            after = (15, "free", None)
        elif kind == "end":
            line.done(x)
            served += 1
            after = (think, "call", None)
        else:
            if kind == "call":
                args, seconds = next(source)
                x = [gh_line.describe(args, github.resource_of(args), "pr-chain", "resume"), None, seconds, clock[0]]
            x[1], ticket, wait = line.ask(x[0], x[1])
            longest = max(longest, clock[0] - x[3])
            after = (max(0.005, min(wait, 10)), "ask", x) if ticket is None else (x[2], "end", ticket)
        heapq.heappush(events, (clock[0] + after[0], next(turn), *after[1:]))
    return served / minutes / len(calls), longest


class Pace(unittest.TestCase):
    """As fast as GitHub's limits allow, and no faster."""

    def setUp(self):
        import gh_line
        self.gh_line, self.clock = gh_line, [1_000_000.0]
        self.line = gh_line.Line("chainbot", tempfile.mkdtemp(prefix="gh731-pace-"), clock=lambda: self.clock[0])
        stock = dict(gh_line.SETTINGS)
        setting = gh_line.setting
        gh_line.setting = lambda name: gh_line.SETTINGS[name][0]
        self.addCleanup(lambda: (gh_line.SETTINGS.clear(), gh_line.SETTINGS.update(stock)))
        self.addCleanup(lambda: setattr(gh_line, "setting", setting))

    def set(self, **values):
        for name, value in values.items():
            self.gh_line.SETTINGS[name] = (value, *self.gh_line.SETTINGS[name][1:])

    def fill(self, args, seconds, minutes, resource="graphql", program="land_pr.py"):
        """Calls one after another, each as soon as the line lets it go: [(start, end)]."""
        call, me, begin, out = self.gh_line.describe(args, resource, program), None, self.clock[0], []
        while self.clock[0] < begin + minutes * 60:
            me, ticket, wait = self.line.ask(call, me)
            if ticket is None:
                self.clock[0] += max(0.01, wait)
                continue
            began, me = self.clock[0], None
            self.clock[0] += seconds
            self.line.done(ticket)
            out.append((began, self.clock[0]))
        return out

    def test_a_busy_host_keeps_its_speed(self):
        self.set(gh_host_share=0.7)
        speed, longest = replay(self.line, self.clock, minutes=20)
        self.assertGreater(speed, 0.95, f"longest wait {longest:.0f} s")
        self.assertLess(longest, 30)

    def test_the_limit_on_run_time_is_kept(self):
        self.set(gh_host_share=0.5)
        calls = self.fill(["api", "graphql", "-f", "query=query{x}"], seconds=3, minutes=10)
        most = max(sum(e - s for s, e in calls if at < e <= at + 60) for at, _ in calls)
        self.assertGreater(most, 20)
        self.assertLessEqual(most, 60 * 0.5 + 3)

    def test_the_start_of_the_program_and_the_connection_are_not_githubs_time(self):
        """GitHub limits the time it works. A call that costs it nothing shows how long the rest takes on this host."""
        self.set(gh_host_share=0.5)
        read = ["api", "graphql", "-f", "query=query{x}"]
        before = len(self.fill(read, seconds=1.0, minutes=5))
        self.clock[0] += 3600
        for _ in range(5):
            self.line.free(1.0)
        self.assertGreater(len(self.fill(read, seconds=1.0, minutes=5)), 1.5 * before)

    def test_only_what_github_marks_as_content_counts_as_content(self):
        """GitHub's API description marks the requests that notify people. Labels and edits are not among them."""
        def content(args, resource="core"):
            return self.gh_line.describe(args, resource, "pr-chain", "run").content
        for args in (api("POST", "issues/1/comments"), api("POST", "issues"), api("POST", "pulls"), api("POST", "pulls/1/reviews"),
                     api("PUT", "pulls/1/merge"), api("PUT", "issues/1/issue-field-values"), ["issue", "create", "--title", "x"],
                     ["pr", "create", "--title", "x"], ["pr", "comment", "1", "--body", "x"], ["pr", "merge", "1"],
                     ["pr", "edit", "1", "--add-reviewer", "x"], ["issue", "close", "1", "--comment", "x"],
                     ["api", "graphql", "-f", "query=mutation{x}"], api("POST", "something/new")):
            self.assertEqual(content(args), 1, args)
        for args in (api("POST", "issues/1/labels"), api("DELETE", "issues/1/labels/x"), api("POST", "labels"),
                     api("PATCH", "issues/comments/1"), api("PATCH", "pulls/1"), api("DELETE", "git/refs/heads/x"),
                     ["issue", "edit", "1", "--add-label", "x"], ["pr", "edit", "1", "--body", "x"], ["label", "create", "x"],
                     ["issue", "close", "1"], api("GET", "issues/1/comments"), ["pr", "view", "1"]):
            self.assertEqual(content(args), 0, args)

    def test_writes_of_every_kind_keep_a_second_apart(self):
        starts = [s for s, _ in self.fill(api("POST", "issues/1/labels"), seconds=0.1, minutes=1, resource="core")]
        self.assertGreater(len(starts), 10)
        self.assertGreaterEqual(min(b - a for a, b in itertools.pairwise(starts)), 0.99)

    def test_the_graphql_quota_of_an_hour_is_counted_here(self):
        """GitHub's own report of what is left has been wrong for GraphQL, whose answers through gh carry no counters."""
        self.set(gh_host_share=0.5, gh_limit_graphql_hour=200)
        calls = self.fill(["pr", "view", "1", "--json", "labels"], seconds=0.1, minutes=90)
        self.assertGreater(len(calls), 100)
        self.assertLessEqual(max(sum(1 for s, _ in calls if at <= s < at + 3600) for at, _ in calls), 100)

    def test_graphql_hourly_quota_uses_the_call_point_cost(self):
        mutation = self.gh_line.describe(["api", "graphql", "-f", "query=mutation{x}"], "graphql", "pr-chain", "run")
        ambiguous = self.gh_line.describe(["pr", "merge", "7"], None, "land_pr.py", "land")
        self.assertEqual((mutation.points, mutation.quota), (5, 5))
        self.assertEqual((ambiguous.points, ambiguous.quota), (7, 7))

    def test_a_call_larger_than_its_configured_quota_never_gets_a_ticket(self):
        self.set(gh_host_share=0.01, gh_normal_part=0.01, gh_limit_rest_points=1, gh_limit_run_seconds=10000)
        call = self.gh_line.Call("core", 1, 0, 0, 0, self.gh_line.NORMAL, "probe", 1.0)
        self.assertIsNone(self.line.ask(call, None)[1])

    def test_no_line_fixture_does_not_mutate_shared_gateway_defaults(self):
        name, old = "gh_host_share", self.gh_line.SETTINGS["gh_host_share"]
        self.gh_line.SETTINGS[name] = (0.37, *old[1:])
        try:
            fixture_config.no_line()
            self.assertEqual(self.gh_line.SETTINGS[name][0], 0.37)
        finally:
            self.gh_line.SETTINGS[name] = old


class Line(unittest.TestCase):
    def setUp(self):
        import gh_line
        self.gh_line, self.now = gh_line, 1_000_000.0
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="gh731-line-"))
        setting = gh_line.setting
        gh_line.setting = lambda name: gh_line.SETTINGS[name][0]
        self.addCleanup(lambda: setattr(gh_line, "setting", setting))

    def line(self, name="chainbot"):
        return self.gh_line.Line(name, self.root, clock=lambda: self.now)

    def call(self, *args, program="pr-chain", command="run"):
        return self.gh_line.describe(args, "graphql", program, command)

    def test_a_day_of_writes_on_two_hosts_stays_under_the_hourly_and_minute_limits(self):
        """Simulated clock: two hosts with the stock share, 300 writes each, all asked for in the same second."""
        sent, queue = [], []
        for host in ("a", "b"):
            line = self.gh_line.Line("chainbot", self.root / host, clock=lambda: self.now)
            queue += [[self.now, line, self.call("issue", "comment", str(i)), None] for i in range(300)]
        while queue:
            queue.sort(key=lambda q: q[0])
            self.now, line, call, me = queue[0]
            me, ticket, wait = line.ask(call, me)
            if ticket is None:
                queue[0][0], queue[0][3] = self.now + max(wait, 0.01), me
                continue
            queue.pop(0)
            line.done(ticket)
            sent.append(self.now)
        self.assertEqual(len(sent), 600)
        for window, limit in ((60, 80), (3600, 500)):
            most = max(sum(1 for t in sent if start <= t < start + window) for start in sent)
            self.assertLessEqual(most, limit)
        self.assertLess(sent[-1] - sent[0], 1.25 * 3600)  # 191 a host fit in the first hour: the room there is gets used

    def test_the_rest_primary_quota_of_an_hour_is_counted_here(self):
        line = self.line()
        self.addCleanup(line.close)
        budget = 5000 * self.gh_line.setting("gh_host_share") * self.gh_line.setting("gh_normal_part")
        count = int(budget) + 1
        batches = ((513, self.now - 260), (700, self.now - 190), (700, self.now - 120))
        rows = [(started, started + 1, started + 1) for number, started in batches for _ in range(number)]
        self.assertEqual(len(rows), count)
        line.open().executemany(
            "INSERT INTO calls(pid,resource,caller,points,quota,wrote,content,started,until,ended,waited) "
            "VALUES(0,'core','prior',1,1,0,0,?,?,?,0)", rows)
        call = self.gh_line.describe(["pr", "view", "7"], "core", "pr-chain", "run")
        _, ticket, wait = line.ask(call)
        self.assertIsNone(ticket, "the host's normal REST primary share is already used")
        self.assertGreater(wait, 0)

    def test_landing_finds_room_when_background_reads_fill_the_line(self):
        line, taken = self.line(), 0
        while line.ask(self.call("pr", "list", command="auto"), None)[1] is not None:
            taken += 1
        self.assertGreater(taken, 0)
        self.assertIsNotNone(line.ask(self.call("pr", "merge", "7", program="land_pr.py"), None)[1])

    def test_a_call_whose_process_died_is_closed_and_still_counted(self):
        line = self.line()
        ticket = line.ask(self.call("issue", "comment", "1"), None)[1]
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        line.set_owner(ticket, gone.pid)
        self.now += 5
        self.assertIsNotNone(line.ask(self.call("pr", "view", "1"), None)[1])
        report = line.report()
        self.assertEqual((report["running"], report["calls"], report["content"]), (2, 2, 1))

    def test_report_includes_callers_and_longest_wait(self):
        line = self.line()
        self.addCleanup(line.close)
        line.open().executemany(
            "INSERT INTO calls(pid,resource,caller,points,quota,wrote,content,started,until,ended,waited) "
            "VALUES(0,'core',?,1,0,0,0,?,?,?,?)",
            [
                ("pr-chain status api", self.now - 10, self.now - 9, self.now - 9, 2.5),
                ("pr-chain status api", self.now - 8, self.now - 7, self.now - 7, 1.0),
                ("land_pr.py land api", self.now - 6, self.now - 5, self.now - 5, 6.0),
            ],
        )
        report = line.report()
        self.assertEqual(report["top"], [("pr-chain status api", 2), ("land_pr.py land api", 1)])
        self.assertEqual(report["waited"], 6.0)

    def test_a_dead_caller_keeps_its_slot_until_the_child_call_can_end(self):
        values = {"gh_parallel": 1, "gh_limit_concurrent": 1, "gh_host_share": 1.0, "gh_normal_part": 1.0}
        setting = self.gh_line.setting
        self.gh_line.setting = lambda name: values.get(name, setting(name))
        self.addCleanup(lambda: setattr(self.gh_line, "setting", setting))
        line = self.line()
        call = self.call("pr", "view", "1")
        ticket = line.ask(call, None)[1]
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        line.set_owner(ticket, gone.pid)
        self.now += 5
        _, next_ticket, _ = line.ask(call, None)
        self.assertIsNone(next_ticket, "the first gh child may still be running in its own session")

    def test_a_running_gh_child_keeps_its_slot_past_the_call_timeout(self):
        values = {"gh_parallel": 1, "gh_limit_concurrent": 1, "gh_host_share": 1.0, "gh_normal_part": 1.0}
        setting = self.gh_line.setting
        self.gh_line.setting = lambda name: values.get(name, setting(name))
        self.addCleanup(lambda: setattr(self.gh_line, "setting", setting))
        line = self.line()
        call = self.gh_line.Call("core", 1, 0, 0, 0, self.gh_line.NORMAL, "probe", 1.0)
        ticket = line.ask(call, None)[1]
        child = subprocess.Popen(["sleep", "5"], start_new_session=True)
        try:
            line.set_owner(ticket, child.pid)
            self.now += 2
            _, next_ticket, _ = line.ask(call, None)
            self.assertIsNone(next_ticket, "an active gh child still owns the only slot after its caller timeout")
        finally:
            child.kill()
            child.wait()

    def one_slot(self):
        values = {"gh_parallel": 1, "gh_limit_concurrent": 1, "gh_host_share": 1.0, "gh_normal_part": 1.0}
        setting = self.gh_line.setting
        self.gh_line.setting = lambda name: values.get(name, setting(name))
        self.addCleanup(lambda: setattr(self.gh_line, "setting", setting))
        return self.line(), self.gh_line.Call("core", 1, 0, 0, 0, self.gh_line.NORMAL, "probe", 5.0)

    def test_a_child_in_the_unknown_owner_gap_keeps_the_slot_after_its_timeout(self):
        line, _ = self.one_slot()
        call = self.gh_line.Call("core", 1, 0, 0, 0, self.gh_line.NORMAL, "probe", 1.0)
        ticket = line.ask(call, None)[1]
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        line.set_owner(ticket, -gone.pid)
        lock_path = line.path.with_name(f"{line.path.name}.{ticket}.child")
        ready = self.root / "child-ready"
        child_fd = getattr(line, "child_fd", None)
        if child_fd:
            code = "import pathlib,sys,time; pathlib.Path(sys.argv[1]).touch(); time.sleep(5)"
            child = subprocess.Popen([sys.executable, "-c", code, str(ready)], pass_fds=(child_fd(ticket),),
                                     start_new_session=True)
        else:
            code = ("import fcntl,pathlib,sys,time; f=open(sys.argv[1], 'a'); fcntl.flock(f, fcntl.LOCK_EX); "
                    "pathlib.Path(sys.argv[2]).touch(); time.sleep(5)")
            child = subprocess.Popen([sys.executable, "-c", code, str(lock_path), str(ready)], start_new_session=True)
        next_ticket = None
        try:
            deadline = time.monotonic() + 2
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ready.exists(), "the detached child did not start")
            line.close()  # the caller died after starting the child but before recording its pid
            self.now += 2
            place, next_ticket, _ = line.ask(call, None)
            self.assertIsNone(next_ticket, "the line granted a second slot while the unknown child still ran")
        finally:
            child.kill()
            child.wait()
            if next_ticket is None:
                self.now += 1
                _, next_ticket, _ = line.ask(call, place)
                self.assertIsNotNone(next_ticket, "the slot did not become available after the child exited")
            line.close()

    def test_a_caller_that_died_before_its_child_was_known_frees_the_slot_after_the_timeout(self):
        line, call = self.one_slot()
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        line.set_owner(line.ask(call, None)[1], -gone.pid)
        line.close()  # the unknown owner's process ended without ever starting a child
        self.now += 2
        me, ticket, _ = line.ask(call, None)
        self.assertIsNone(ticket, "the unknown child may still run until its timeout")
        self.now += 4
        self.assertIsNotNone(line.ask(call, me)[1], "nothing else can ever free this slot")

    def test_a_reused_process_number_cannot_hold_a_slot_for_more_than_an_hour(self):
        line, call = self.one_slot()
        line.set_owner(line.ask(call, None)[1], os.getpid())
        self.now += self.gh_line.setting("gh_hour_seconds") + 6
        self.assertIsNotNone(line.ask(call, None)[1])

    def test_the_default_runner_reports_the_child_it_started(self):
        import github
        seen, started = [], github.child_started
        github.child_started = seen.append
        try:
            code = "import os; print(os.getpid())"
            done = github._default_spawn([sys.executable, "-c", code], timeout=30)
            late = github._default_spawn([sys.executable, "-c", "import time; time.sleep(60)"], timeout=0.5)
        finally:
            github.child_started = started
        self.assertEqual((done.returncode, seen[0]), (0, int(done.stdout)))
        self.assertEqual((late.returncode, len(seen)), (124, 2))
        self.assertFalse(self.gh_line._alive(seen[1]), "a timed out child is stopped")

    def test_a_line_that_cannot_be_written_stops_the_call(self):
        import github
        (self.root / "state").write_text("a file where the folder should be")
        started = []
        github.set_spawn(lambda argv, **kw: started.append(argv) or subprocess.CompletedProcess(argv, 0, "chainbot", ""))
        old = os.environ["PR_CHAIN_STATE_DIR"]
        os.environ["PR_CHAIN_STATE_DIR"] = str(self.root / "state")
        try:
            with self.assertRaises(github.GitHubError):
                github.run(["issue", "comment", "1", "--body", "x"])
        finally:
            os.environ["PR_CHAIN_STATE_DIR"] = old
            github.set_spawn(None)
        self.assertFalse([a for a in started if "comment" in a])


    def test_records_from_a_clock_that_ran_ahead_hold_nobody_up(self):
        """A computer that starts with a wrong clock and then sets it back: the line must not wait until that time comes."""
        line = self.line()
        self.now += 7200
        line.done(line.ask(self.call("issue", "comment", "1"), None)[1])
        self.assertIsNone(line.ask(self.call("issue", "comment", "2"), None)[1])  # still in line when the clock changes
        self.now -= 7200
        self.assertLess(line.ask(self.call("issue", "comment", "3"), None)[2], 60)

    def test_a_second_caller_in_one_program_leaves_the_first_one_s_lock_alone(self):
        """Closing any descriptor of a file drops every lock the program holds on it. Without its lock another program may
        clear the records away under a line that is in use, which then fails with "disk I/O error"."""
        first, second = self.line(), self.line()
        first.done(first.ask(self.call("issue", "list"), None)[1])
        second.open()
        # SQLite leaves the write-ahead log only when no other program has the file open.
        alone = "import sqlite3, sys\nprint(sqlite3.connect(sys.argv[1], timeout=0).execute('PRAGMA journal_mode=DELETE').fetchone())"
        other = subprocess.run([sys.executable, "-B", "-c", alone, str(first.path)], capture_output=True, text=True, check=False)
        self.assertIn("database is locked", other.stderr, other.stdout)
        first.close()
        second.close()


class Records(unittest.TestCase):
    """A gateway that cannot keep its records fails at once and says so. It never hangs, never loses the answer of a call
    GitHub carried out, and never keeps a slot longer than the call may take."""

    def test_a_folder_that_cannot_be_used_stops_the_call_at_once(self):
        import github
        gh = Gh()
        with gateway(gh) as state:
            github.run(LABELS)  # from here on the account is known
            shutil.rmtree(state)
            state.write_text("a file where the folder should be")
            with self.assertRaisesRegex(github.GitHubError, "cannot keep its records"):
                within(5, lambda: github.run(COMMENT))
            self.assertEqual(github.paused_until(), 0)  # GitHub did not say stop, so nobody waits for GitHub
        self.assertEqual(gh.sent, [LABELS])

    def test_the_first_calls_of_a_host_wait_for_the_one_that_makes_the_file(self):
        """Loops that start together where there is no line yet: SQLite does not wait by itself for another program that
        is changing the file at that moment, and nothing is wrong with the records."""
        import github
        gh = Gh()
        with gateway(gh) as state:
            (state / "gh-limit").mkdir(parents=True)
            other = sqlite3.connect(state / "gh-limit" / "chainbot.line.db", isolation_level=None, check_same_thread=False)
            other.execute("BEGIN IMMEDIATE")
            ready = threading.Timer(0.5, other.close)
            ready.start()
            self.assertEqual(within(20, lambda: github.run(COMMENT)).returncode, 0)
            ready.join()
        self.assertEqual(gh.sent, [COMMENT])

    def test_a_file_that_was_left_half_made_is_finished(self):
        """A program that is killed while it makes the tables must not stop every later call of the host."""
        import github
        gh = Gh()
        with gateway(gh, gh_write_gap_seconds=0) as state:
            github.run(COMMENT)
            sql(state, "DROP TABLE free")
            sql(state, "PRAGMA user_version = 0")
            self.assertEqual(github.run(COMMENT).returncode, 0)
        self.assertEqual(gh.sent, [COMMENT] * 2)

    def test_a_guard_file_that_cannot_be_read_or_replaced_stops_the_call_at_once(self):
        import github
        gh = Gh()
        with gateway(gh) as state:
            unusable(state / "gh-limit" / "chainbot.graphql.json")
            with self.assertRaisesRegex(github.GitHubError, "cannot keep its records"):
                within(5, lambda: github.run(LABELS))
        self.assertEqual(gh.sent, [])

    def test_the_answer_is_kept_when_the_end_of_the_call_cannot_be_saved(self):
        import github
        url = "https://example.invalid/o/r/issues/1#issuecomment-9"
        with gateway(None) as state:
            gh = Gh(during=lambda: sql(state, FULL), answer=(0, url, ""))
            github.set_spawn(gh)
            done = within(5, lambda: github.run(COMMENT, check=True))
            self.assertEqual((done.returncode, done.stdout, gh.sent), (0, url, [COMMENT]))
            with self.assertRaisesRegex(github.GitHubError, "cannot keep its records"):  # the next call is not sent uncounted
                sql(state, "CREATE TRIGGER fuller BEFORE INSERT ON calls BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END")
                within(5, lambda: github.run(LABELS))
            self.assertEqual(gh.sent, [COMMENT])

    def test_the_error_of_a_call_is_kept_when_its_end_cannot_be_saved(self):
        import github
        with gateway(None) as state:
            def time_out():
                sql(state, FULL)
                raise RuntimeError("gh: timed out after 300 s")
            github.set_spawn(Gh(during=time_out))
            with self.assertRaisesRegex(RuntimeError, "timed out after 300 s"):
                within(5, lambda: github.run(COMMENT))

    def test_the_answer_is_kept_when_the_guard_cannot_count_the_call(self):
        import github
        with gateway(None) as state:
            gh = Gh(during=lambda: unusable(state / "gh-limit" / ".lock"), answer=(0, "done", ""))
            github.set_spawn(gh)
            done = within(5, lambda: github.run(REST_COMMENT, check=True))
        self.assertEqual((done.stdout, gh.sent), ("done", [REST_COMMENT]))

    def test_a_refusal_that_cannot_be_saved_stops_the_call_and_keeps_what_it_made(self):
        import github
        url = "https://example.invalid/o/r/pull/5"
        for printed, wants in (("", None), (url, url)):
            with self.subTest(printed=printed), gateway(None) as state:
                gh = Gh(during=lambda state=state: unusable(state / "gh-limit" / ".lock"), answer=(1, printed, REFUSED))
                github.set_spawn(gh)
                if wants is None:  # the others would not hear of the block, so this call does not wait it out in silence
                    with self.assertRaisesRegex(github.GitHubError, "cannot keep its records"):
                        within(5, lambda: github.run(COMMENT))
                else:
                    done = within(5, lambda: github.run(COMMENT))
                    self.assertEqual((done.returncode, done.stdout), (github.EX_LIMITED, wants))
                self.assertEqual(gh.sent, [COMMENT])

    def test_a_slot_is_free_again_when_the_time_of_its_call_is_up(self):
        """The end of a call was not saved, and its process lives on, as a loop or a board does."""
        import github
        with gateway(None, gh_parallel=1, gh_poll_seconds=0.05) as state:
            gh = Gh(during=lambda: sql(state, FULL))
            github.set_spawn(gh)
            began = time.monotonic()
            with contextlib.suppress(sqlite3.Error):
                github.run(COMMENT, timeout=2)
            sql(state, "DROP TRIGGER full")
            gh.during = None
            self.assertEqual(within(8, lambda: github.run(LABELS)).returncode, 0)
            self.assertGreater(time.monotonic() - began, 1.5)  # not before: the call could still have been running
        self.assertEqual(gh.sent, [COMMENT, LABELS])

    def test_a_read_that_waits_in_line_does_not_hold_up_a_caller_with_less_patience(self):
        """Processes that want the same read wait for the one that makes it. That one may wait an hour; a board may not."""
        import github
        gh = Gh(answer=(0, "HTTP/2.0 200 OK\r\n\r\n{}", ""))
        with gateway(gh, gh_line_stale_seconds=1) as state:
            guard = github.guard_for()
            guard.trip("core", "secondary", time.time() + 600)

            def read(patience):
                with github.wait_at_most(patience):
                    return github.Client("o/r", state.parent / "work").get("repos/o/r/pulls/1")
            patient = threading.Thread(target=read, args=(3600,), daemon=True)
            patient.start()
            time.sleep(0.5)  # it holds the read now
            with self.assertRaises(github.Limited):
                within(5, lambda: read(0.2))
            guard._update("core", lambda d, now: d.update(blocked_until=0))
            patient.join(10)
            self.assertFalse(patient.is_alive())


    def test_a_caller_whose_turn_has_come_never_waits_for_one_still_in_line(self):
        """A background pass may stand in line for long with the same read. A landing that goes first sends it itself (#742)."""
        import github
        gh = Gh(answer=(0, "HTTP/2.0 200 OK\r\n\r\n{\"n\": 1}", ""))
        with gateway(gh, gh_same_read_wait_seconds=0.1, gh_poll_seconds=0.05) as state:
            path, work = "repos/o/r/pulls/1", state.parent / "work"
            with github.Client("o/r", work)._key_lock(path + "#" + github._shape_id(None)):  # it stands in line and has no turn
                self.assertEqual(within(5, lambda: github.Client("o/r", work).get(path)), {"n": 1})

    def test_a_turn_is_handed_back_at_once_while_another_sends_the_same_read(self):
        """A turn that waits is a turn nobody else can use (#742)."""
        import github
        with gateway(Gh(), gh_same_read_wait_seconds=1) as state:
            sender, other = (github.Client("o/r", state.parent / "work") for _ in range(2))
            out, stop, took = threading.Event(), threading.Event(), []

            def send(answered):
                self.assertFalse(answered())  # its turn: it sends
                out.set()
                stop.wait(10)
                return {"n": 1}

            def ask(answered):
                start = time.monotonic()
                self.assertIsNone(answered())  # the other one is sending
                took.append(time.monotonic() - start)
                stop.set()
                sending.join(10)
                self.assertTrue(answered())
            sending = threading.Thread(target=sender._query, args=("graphql:x", 0, send), daemon=True)
            sending.start()
            self.assertTrue(out.wait(10))
            asked, github.time = github.time, types.SimpleNamespace(**{**vars(time), "time": lambda: time.time() - 60})
            try:  # it asked before the other one sent, so that answer is good for it
                self.assertEqual(within(10, lambda: other._query("graphql:x", 0, ask)), {"n": 1})
            finally:
                github.time = asked
        self.assertLess(took[0], 0.5)

    def test_processes_that_want_the_same_read_send_it_once_also_after_a_block(self):
        import github
        gh = Gh(answer=(0, "HTTP/2.0 200 OK\r\n\r\n{\"n\": 1}", ""))
        with gateway(gh, gh_line_stale_seconds=1, gh_same_read_wait_seconds=0.1, gh_poll_seconds=0.05) as state:
            guard, got = github.guard_for(), []
            guard.trip("core", "secondary", time.time() + 600)
            readers = [threading.Thread(target=lambda: got.append(
                github.Client("o/r", state.parent / "work").get("repos/o/r/pulls", max_age=0)), daemon=True) for _ in range(4)]
            [t.start() for t in readers]
            time.sleep(1)  # all four wait out the block now
            guard._update("core", lambda d, now: d.update(blocked_until=0))
            [t.join(10) for t in readers]
        self.assertEqual((got, len(gh.sent)), ([{"n": 1}] * 4, 1))

    def test_graphql_reads_that_wait_on_a_block_share_the_answer(self):
        import github
        answer = json.dumps({"data": {"repository": {"issues": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [{"number": 1, "issueDependenciesSummary": {"blockedBy": 0}}],
        }}}})
        gh = Gh(answer=(0, answer, ""))
        with gateway(gh, gh_line_stale_seconds=1, gh_same_read_wait_seconds=0.1, gh_poll_seconds=0.05) as state:
            guard, got = github.guard_for(), []
            guard.trip("graphql", "secondary", time.time() + 600)
            readers = [threading.Thread(target=lambda: got.append(
                github.Client("o/r", state.parent / "work").issue_dependency_counts(max_age=0)), daemon=True)
                for _ in range(4)]
            [t.start() for t in readers]
            time.sleep(1)
            guard._update("graphql", lambda d, now: d.update(blocked_until=0))
            [t.join(10) for t in readers]
        self.assertEqual((got, len(gh.sent)), ([{1: 0}] * 4, 1))


class Heartbeat(unittest.TestCase):
    def test_a_heartbeat_note_never_holds_up_the_next_renewal(self):
        """The thread that renews a claim also posts a note. Were it to wait out a long block, the claim would look abandoned."""
        import gh_line
        import github
        import shared_steps
        import shared_visibility

        class Note:
            def __init__(self, *_args):
                pass

            def event(self, *_args, **_kw):
                github.run(["issue", "comment", "1", "--body", "x"], check=True)
        logged, saved = [], (os.environ["PR_CHAIN_STATE_DIR"], shared_visibility.Visibility)
        os.environ["PR_CHAIN_STATE_DIR"] = tempfile.mkdtemp(prefix="gh731-beat-")
        shared_visibility.Visibility = Note
        gh_line.SETTINGS["gh_heartbeat_wait_max_seconds"] = (0.2, 0, 3600, "seconds", "")
        github.set_spawn(lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "chainbot", ""))
        try:
            for resource in github.RESOURCES:
                github.guard_for().trip(resource, "secondary", time.time() + 600)
            ctx = types.SimpleNamespace(pc=types.SimpleNamespace(DRY=False, log=logged.append),
                                        shared=types.SimpleNamespace(config={}))
            owner = types.SimpleNamespace(kind="issue", number=1, authority=None, snapshot=None)
            beat = threading.Thread(target=shared_steps._visibility, args=(ctx, owner, "heartbeat:1"),
                                    kwargs={"message": "alive"}, daemon=True)
            beat.start()
            beat.join(5)
            self.assertFalse(beat.is_alive(), "the heartbeat waits out the block")
            self.assertIn("skipped", " ".join(logged))
        finally:
            os.environ["PR_CHAIN_STATE_DIR"], shared_visibility.Visibility = saved
            github.set_spawn(None)


class RepeatedRead(unittest.TestCase):
    def test_the_date_in_the_issue_list_is_handed_over(self):
        """The cause of #731: without it each old failure costs one GraphQL read on every pass."""
        import shared_steps
        dates = {}
        pc = types.SimpleNamespace(
            BLOCK_LABELS=(), excluded_issues=dict, build_history=dict, log=lambda m: None,
            local_issue_work=lambda n, history, **kw: dates.update({n: kw.get("issue_updated_at")}) or "failed before")
        ctx = types.SimpleNamespace(pc=pc)
        rows = [{"number": n, "title": "t", "labels": [{"name": "bug"}], "assignees": [],
                 "updatedAt": f"2026-12-0{n}T00:00:00Z"} for n in (1, 2, 3)]
        old, shared_steps._settings = shared_steps._settings, lambda ctx, step: {}
        try:
            self.assertEqual(shared_steps._eligible_issues(ctx, [], rows), [])
        finally:
            shared_steps._settings = old
        self.assertEqual(dates, {r["number"]: r["updatedAt"] for r in rows})


class SettingsFingerprintTests(unittest.TestCase):
    """How fast this host may call GitHub says nothing about a checkpoint, so changing it strands no saved work."""

    def test_the_line_s_settings_leave_saved_work_usable(self):
        from shared_steps import checkpoint_config_version

        manifest = {"settings": {"repo": {"slug": "a/b"}}, "workflow": {}}
        tuned = {"settings": {**manifest["settings"], "tuning": {"gh_host_share": 0.7}}, "workflow": {}}
        self.assertEqual(checkpoint_config_version(manifest), checkpoint_config_version(tuned))


if __name__ == "__main__":
    unittest.main()
