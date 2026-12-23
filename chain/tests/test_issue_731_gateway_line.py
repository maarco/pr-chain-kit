"""#731: every GitHub call of a host waits its turn in one line, so no documented limit is reached and no call is lost.

A fake GitHub listens on localhost and enforces GitHub's documented limits. A minute lasts MINUTE seconds here, so the
same code and the same numbers run in a short time. A fake `gh` passes each command on to it. HOME, the state folder and
the configuration are throwaway folders; the real GitHub is never called."""
import json
import os
import pathlib
import socketserver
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
import fixture_config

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
        now, write = time.monotonic(), args[1] not in ("view", "list")
        with self.lock:
            points = 5 if write else 1
            self.rows = [r for r in self.rows if r["at"] > now - HOUR]
            minute = [r for r in self.rows if r["at"] > now - MINUTE]
            seen = {"concurrent": self.running + 1, "graphql": points + sum(r["points"] for r in minute),
                    "content_minute": write + sum(r["write"] for r in minute),
                    "content_hour": write + sum(r["write"] for r in self.rows)}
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
            row = {"at": now, "points": points, "write": write, "cpu": self.work}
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
        if p.returncode:
            raise AssertionError(err[-600:])
        codes += json.loads(out.splitlines()[-1])
    return codes


class Storm(unittest.TestCase):
    def test_five_loops_starting_20_pull_requests_at_once_reach_no_limit(self):
        with FakeGitHub() as github:
            codes = run_loops(environment(github), loops=5, prs=20)
            self.assertEqual(github.refused, [], f"GitHub refused {len(github.refused)} calls; peaks {github.peak}")
            self.assertEqual(codes, [0] * 300)
            writes = [d for d in github.done if d != "read"]
            self.assertEqual((len(writes), len(set(writes)), len(github.done)), (200, 200, 300))  # none lost, none twice

    def test_a_refusal_makes_callers_wait_and_then_finish(self):
        with FakeGitHub(refuse_first=8) as github:
            env = environment(github, gh_block_min_seconds=1, gh_block_first_seconds=1, gh_block_max_seconds=2)
            codes = run_loops(env, loops=3, prs=4)
            self.assertEqual(codes, [0] * 36)
            self.assertEqual(sorted(d for d in github.done if d != "read"),
                             sorted(f"loop{i}-{n}-{w}" for i in range(3) for n in range(4) for w in ("comment", "label")))
            self.assertEqual(len(github.refused), 8)
            first_ok = min(r["at"] for r in github.rows)
            self.assertGreaterEqual(first_ok - github.refused_at[0], 0.9)  # nobody went out during the block


class Line(unittest.TestCase):
    def setUp(self):
        import gh_line
        self.gh_line, self.now = gh_line, 1_000_000.0
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="gh731-line-"))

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
        self.assertEqual((report["running"], report["calls"], report["content"]), (1, 2, 1))

    def test_a_line_that_cannot_be_written_stops_the_call(self):
        import github
        (self.root / "state").write_text("a file where the folder should be")
        started = []
        github.set_spawn(lambda argv, **kw: started.append(argv) or subprocess.CompletedProcess(argv, 0, "chainbot", ""))
        old = os.environ["PR_CHAIN_STATE_DIR"]
        os.environ["PR_CHAIN_STATE_DIR"] = str(self.root / "state")
        try:
            with self.assertRaises((github.GitHubError, OSError)):
                github.run(["issue", "comment", "1", "--body", "x"])
        finally:
            os.environ["PR_CHAIN_STATE_DIR"] = old
            github.set_spawn(None)
        self.assertFalse([a for a in started if "comment" in a])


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


if __name__ == "__main__":
    unittest.main()
