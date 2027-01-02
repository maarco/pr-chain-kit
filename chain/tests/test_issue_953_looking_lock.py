"""#953: a resume pass that works on no pull request holds no thread, and no second pass starts beside it."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


pc = load("issue953_chain", "bin/pr-chain")
loop = load("issue953_loop", "bin/pr-chain-loop")
loop.UPDATE_ROOT = None
import chain_engine  # noqa: E402
import shared_activity  # noqa: E402

# A resume pass as its own process: it looks, and each line it reads switches between work and looking.
PASS = """
import sys
from pathlib import Path
import shared_activity
shared_activity.start_looking(Path(sys.argv[1]))
print("ready", flush=True)
for line in sys.stdin:
    shared_activity.looking(line.strip() == "look")
    print("ready", flush=True)
"""


class Pass:
    def __init__(self, test, work):
        self.process = subprocess.Popen([sys.executable, "-B", "-c", PASS, str(work)], cwd=ROOT / "chain", text=True,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        test.addCleanup(self.end)
        self.pid, self.returncode, self.poll = self.process.pid, 0, self.process.poll
        assert self.process.stdout.readline() == "ready\n"

    def say(self, word):
        self.process.stdin.write(word + "\n")
        self.process.stdin.flush()
        assert self.process.stdout.readline() == "ready\n"

    def end(self):
        self.process.kill()
        self.process.wait()
        self.process.stdin.close()
        self.process.stdout.close()


class LookingLock(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="pr-chain-953-")
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)

    def seen_from_outside(self):
        """What the loop reads about this test's own process."""
        code = "import sys; from pathlib import Path; import shared_activity as s; print(s.is_looking(Path(sys.argv[1]), int(sys.argv[2])))"
        return subprocess.run([sys.executable, "-B", "-c", code, str(self.work), str(os.getpid())], cwd=ROOT / "chain",
                              capture_output=True, text=True, check=True).stdout.strip() == "True"

    def test_a_pass_looks_only_while_it_holds_the_lock(self):
        first, second = Pass(self, self.work), Pass(self, self.work)
        self.assertTrue(shared_activity.is_looking(self.work, first.pid))
        first.say("work")
        self.assertFalse(shared_activity.is_looking(self.work, first.pid))
        self.assertTrue(shared_activity.is_looking(self.work, second.pid), "one pass must not speak for the other")
        first.say("look")
        self.assertTrue(shared_activity.is_looking(self.work, first.pid))

    def test_everything_else_reads_as_working(self):
        self.assertFalse(shared_activity.is_looking(self.work, os.getpid()), "a pass that never said it looks")
        dead, lost = Pass(self, self.work), Pass(self, self.work)
        dead.end()
        self.assertFalse(shared_activity.is_looking(self.work, dead.pid), "a pass that was killed")
        (self.work / "resume-looking").unlink()
        self.assertFalse(shared_activity.is_looking(self.work, lost.pid), "a lost file")

    def test_the_resume_command_looks_until_a_claimed_run_starts_a_step(self):
        seen = {}

        def step(name, outcome, owner=None):
            def handler(ctx, _args):
                seen[name] = self.seen_from_outside()
                ctx.shared.owner = owner or ctx.shared.owner
                return outcome
            return handler

        owner = SimpleNamespace(kind="pr", number=5, generation="g")
        steps = {"look": step("before the claim", "claimed", owner), "work": step("after the claim", "ended")}
        nodes = {"look": {"do": "look", "next": {"claimed": "work"}}, "work": {"do": "work", "next": {}}}
        ctx = SimpleNamespace(pc=pc, pr=5, a=SimpleNamespace(), node=None, why="", ended="DONE", limits={},
                              counts=defaultdict(int), shared=SimpleNamespace(owner=None))

        def one_pass(_a, workers):
            self.assertEqual(workers, 1)
            with shared_activity.Activity(self.work) as activity:
                chain_engine._run_nodes(ctx, ctx.a, "look", nodes, {}, activity)
            seen["after the run"] = self.seen_from_outside()

        with (patch.object(pc, "WORK", self.work), patch.object(pc, "shared_resume_all", one_pass), patch.object(pc, "log"),
              patch.object(chain_engine.shared_steps, "before_node", lambda *_: True),
              patch.object(chain_engine, "_finish", lambda *_: "DONE"),
              patch.object(chain_engine, "stage_arguments", lambda a, _node: a),
              patch.dict(chain_engine.chain_steps.STEPS, steps)):
            pc.resume_all(SimpleNamespace())
        self.assertEqual(seen, {"before the claim": True, "after the claim": False, "after the run": True})

    def lap(self, threads, passes, work_at=None):
        """The real loop with a clock of its own; returns what it started, as (seconds, command)."""
        now, started = [1000.0], []

        def spawn(_log, command, *_args, **_kwargs):
            started.append((now[0] - 1000, command))
            if command == "resume":
                passes.append(Pass(self, self.work))
                return passes[-1], 0
            return SimpleNamespace(pid=0, returncode=0, poll=lambda: 0 if command == "batch-step" else None), 0

        def nap(seconds):
            now[0] += max(seconds, 1)
            if work_at and now[0] - 1000 >= work_at and len(passes) == 1:
                passes[0].say("work")
            if now[0] > 1900:
                (self.work / "STOP").touch()

        clock = types.SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0], strftime=time.strftime,
                                      localtime=time.localtime, sleep=lambda s: now.__setitem__(0, now[0] + s))
        with (patch.object(loop, "time", clock), patch.object(loop, "WORK", self.work), patch.object(loop, "STOP", self.work / "STOP"),
              patch.object(loop, "spawn_logged_current", spawn), patch.object(loop, "nap", nap),
              patch.object(loop, "threads", lambda: threads), patch.object(loop, "chains_out", lambda: 0),
              patch.object(loop, "poll_budget", lambda: None), patch.object(loop, "start_pause", lambda: 0),
              patch.object(loop, "say", lambda *_: None), patch.object(loop, "slot_ended", lambda *_: None),
              patch.object(loop, "ended", lambda *_: ""), patch.object(loop, "last_result", lambda *_: "READY")):
            loop.main()
        return started

    def test_a_pass_that_only_looks_leaves_every_thread_to_new_work(self):
        started = [command for _, command in self.lap(3, [])]
        self.assertEqual((started.count("auto"), started.count("resume")), (3, 1), started)

    def test_a_pass_that_works_holds_a_thread_and_a_second_one_starts(self):
        passes = []
        started = self.lap(3, passes, work_at=1)
        self.assertEqual([command for _, command in started].count("resume"), 2, started)
        resume_starts = [at for at, command in started if command == "resume"]
        self.assertGreaterEqual(resume_starts[1], 180, started)
        with patch.object(loop, "WORK", self.work), patch.object(loop, "chains_out", lambda: 0):
            running = {"resume": [passes[0], None, 0], "resume2": [passes[1], None, 0], "auto1": [None, None, 0], "batch-step": [None, None, 0]}
            self.assertEqual(loop.threads_out(running), (2, 1), "one works, one looks, one is new work")


if __name__ == "__main__":
    unittest.main()
