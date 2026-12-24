"""#743: a `gh` that people, scripts and skills start takes a turn in the host's line and then becomes the real `gh`. It never
stands in the way: without a turn the real `gh` starts all the same, and one line on stderr says that it is not counted."""
import json
import os
import pty
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import unittest

import fixture_config
from fake_github_rest import ROOT, FakeGitHub, Host

STAND_IN = ROOT / "bin" / "gh-stand-in"
READ = ["api", "repos/example-org/example-repo/issues/7"]
REAL = """#!{python} -IS
import os, signal, sys, time
a = sys.argv[1:]
if a[:2] == ["auth", "token"]: print(os.environ.get("GH_TOKEN", "")); sys.exit()
if a[:2] == ["api", "user"]: print("chainbot"); sys.exit()
if "slow" in a:
    signal.signal(signal.SIGTERM, lambda *_: (print("told to stop", flush=True), sys.exit(7)))
    print(os.getpid(), flush=True); time.sleep(30)
print("args", a, "tty", sys.stdin.isatty(), sys.stdout.isatty())
if not sys.stdin.isatty(): print("stdin", sys.stdin.read())
print("problem", file=sys.stderr); sys.exit(3)
"""


class StandIn(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()
        self.host = Host(self.github, tuning={"gh_board_wait_max_seconds": 20, "gh_wait_max_seconds": 20, "gh_poll_seconds": 0.05, "gh_parallel": 10})
        self.addCleanup(self.host.close)
        self.real = self.host.home / "bin" / "gh"
        first = self.host.home / "first"
        first.mkdir()
        (first / "gh").symlink_to(STAND_IN)  # what a shell finds; the stand-in must not find it
        self.env = {**self.host.env, "PATH": f"{first}{os.pathsep}{self.host.env['PATH']}"}
        self.db = self.host.home / "s" / "gh-limit" / "chainbot.line.db"

    def other_gh(self):
        self.real.write_text(REAL.format(python=sys.executable))

    def gh(self, *args, script=STAND_IN, **env):
        return subprocess.run([sys.executable, "-B", str(script), *args], env={**self.env, **env}, cwd=self.host.home,
                              capture_output=True, text=True, input=env.pop("stdin", "typed"), timeout=60, check=False)

    def rows(self, what="caller, ended IS NOT NULL"):
        if not self.db.exists():
            return []
        db = sqlite3.connect(self.db)
        try:
            return db.execute(f"SELECT {what} FROM calls ORDER BY id").fetchall()
        finally:
            db.close()

    def ended(self, count):
        """The rows, once every call has its end: it is noted just after the real gh is gone."""
        last = time.monotonic() + 10
        while time.monotonic() < last and not (len(rows := self.rows()) == count and all(done for _, done in rows)):
            time.sleep(0.02)
        self.assertEqual([done for _, done in rows], [1] * count)
        return [caller for caller, _ in rows]

    def test_a_typed_call_is_counted_and_gets_the_real_answer(self):
        done = self.gh(*READ)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("Title 7", done.stdout)
        self.assertEqual(self.ended(1), ["gh api"])
        self.assertEqual([c["args"] for c in self.github.calls], [READ])

    def test_arguments_input_output_and_exit_code_are_the_real_ones(self):
        self.other_gh()
        done = self.gh("pr", "view", "1 2", "--json", "é")
        self.assertEqual((done.returncode, done.stderr), (3, "problem\n"))
        self.assertEqual(done.stdout, "args ['pr', 'view', '1 2', '--json', 'é'] tty False False\nstdin typed\n")
        self.real.write_text("#!/bin/sh\nkill -PIPE $$\necho 'Python made it deaf to this signal'\n")
        self.assertEqual(self.gh("pr", "view").returncode, -signal.SIGPIPE)

    def test_a_terminal_stays_a_terminal(self):
        self.other_gh()
        master, slave = pty.openpty()
        p = subprocess.Popen([sys.executable, "-B", str(STAND_IN), "pr", "view"], env=self.env, stdin=slave, stdout=slave, stderr=slave)
        self.assertEqual(p.wait(30), 3)
        self.assertIn(b"tty True True", os.read(master, 4096))
        os.close(slave)
        os.close(master)

    def test_the_process_becomes_the_real_gh_so_signals_reach_it(self):
        self.other_gh()
        p = subprocess.Popen([sys.executable, "-B", str(STAND_IN), "pr", "view", "slow"], env=self.env, stdout=subprocess.PIPE, text=True)
        self.assertEqual(int(p.stdout.readline()), p.pid)
        self.assertEqual(self.rows(), [("gh pr view", 0)])  # it runs, and holds its turn
        p.send_signal(signal.SIGTERM)
        self.assertEqual((p.communicate(timeout=20)[0], p.returncode), ("told to stop\n", 7))
        self.assertEqual(self.ended(1), ["gh pr view"])

    def test_a_typed_call_waits_for_its_turn(self):
        self.gh(*READ)
        db = sqlite3.connect(self.db)
        now = time.time()  # ten calls of this very process are out: the host's most
        db.executemany("INSERT INTO calls(pid, resource, caller, points, quota, wrote, content, started, until) "
                       "VALUES (?, 'core', 'x', 0, 0, 0, 0, ?, ?)", [(os.getpid(), now, now + 60)] * 10)
        db.commit()
        p = subprocess.Popen([sys.executable, "-B", str(STAND_IN), *READ], env=self.env, stdout=subprocess.DEVNULL)
        time.sleep(1.5)
        self.assertEqual((p.poll(), len(self.github.calls)), (None, 1))
        db.execute("UPDATE calls SET ended = ? WHERE caller = 'x'", (time.time(),))
        db.commit()
        db.close()
        self.assertEqual((p.wait(20), len(self.github.calls)), (0, 2))

    def test_what_never_talks_to_github_takes_no_turn(self):
        self.other_gh()
        for args in ([], ["--version"], ["version"], ["help", "pr"], ["pr", "create", "--help"], ["auth", "status"],
                     ["config", "list"], ["completion", "-s", "zsh"], ["alias", "list"], ["api", "rate_limit"]):
            done = self.gh(*args)
            self.assertEqual((done.returncode, done.stderr), (3, "problem\n"), args)
        self.assertEqual(self.rows(), [])
        self.assertFalse((self.host.home / "s").exists())  # it did not even look
        self.gh("issue", "comment", "1", "--body", "--help")
        self.assertEqual(self.ended(1), ["gh issue comment"])

    def test_reads_that_are_no_writes_are_not_counted_as_new_content(self):
        self.other_gh()
        for args in (["search", "prs", "x"], ["repo", "clone", "a/b"], ["pr", "checkout", "1"], ["browse", "12"]):
            self.gh(*args)
        self.assertEqual(self.rows("wrote, content"), [(0, 0)] * 4)

    def full(self, **tuning):
        """Fill the line with ten calls of this very process, the host's most; the settings a typed call then runs with."""
        self.gh(*READ)
        db, now = sqlite3.connect(self.db), time.time()
        db.executemany("INSERT INTO calls(pid, resource, caller, points, quota, wrote, content, started, until) "
                       "VALUES (?, 'core', 'x', 0, 0, 0, 0, ?, ?)", [(os.getpid(), now, now + 60)] * 10)
        db.commit()
        db.close()
        settings = json.loads((ROOT / "chain/tests/test-settings.json").read_text())
        settings["tuning"].update({"gh_poll_seconds": 0.05, "gh_parallel": 10, **tuning})
        return {**self.env, "PR_CHAIN_CONFIG": fixture_config.make(settings)}

    def test_at_the_end_of_its_wait_the_real_gh_starts_and_says_it_is_not_counted(self):
        env = self.full(gh_wait_max_seconds=1)
        done = self.gh(*READ, PR_CHAIN_CONFIG=env["PR_CHAIN_CONFIG"])
        self.assertEqual(done.returncode, 0)
        self.assertIn("Title 7", done.stdout)
        self.assertRegex(done.stderr, r"\Agh: pr-chain does not count this call: .+\n\Z")
        self.assertEqual(len(self.rows()), 11)

    def test_a_script_waits_as_long_as_the_kit_and_a_person_does_not(self):
        env = self.full(gh_board_wait_max_seconds=1, gh_wait_max_seconds=600)
        argv = [sys.executable, "-B", str(STAND_IN), *READ]
        script = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        self.addCleanup(script.kill)
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        person = subprocess.run(argv, env=env, stdin=slave, capture_output=True, text=True, timeout=30, check=False)
        os.close(slave)
        self.assertIn("does not count this call", person.stderr)
        time.sleep(1.5)  # the script has now waited longer than a person does
        self.assertEqual((script.poll(), len(self.github.calls)), (None, 2))  # the first call and the person's
        db = sqlite3.connect(self.db)
        db.execute("UPDATE calls SET ended = ? WHERE caller = 'x'", (time.time(),))
        db.commit()
        db.close()
        self.assertEqual((script.wait(20), len(self.github.calls)), (0, 3))

    def test_a_script_waits_out_a_pause_of_github_and_says_so(self):
        env = self.full(gh_board_wait_max_seconds=0, gh_wait_max_seconds=600)
        guard = self.db.with_name("chainbot.core.json")
        until = time.time() + 4
        guard.write_text(json.dumps({"blocked_until": until, "reason": "secondary"}))
        db = sqlite3.connect(self.db)
        db.execute("UPDATE calls SET ended = ? WHERE caller = 'x'", (time.time(),))
        db.commit()
        db.close()
        done = subprocess.run([sys.executable, "-B", str(STAND_IN), *READ], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=40, check=False)
        self.assertGreaterEqual(time.time(), until)
        self.assertEqual(done.returncode, 0)
        self.assertRegex(done.stderr, r"\Agh: waits for GitHub: .+\n\Z")

    def test_a_line_that_cannot_be_opened_stops_nobody(self):
        self.gh(*READ)
        self.ended(1)
        for name in self.db.parent.glob("chainbot.line.db*"):
            name.unlink()
        (self.db / "x").mkdir(parents=True)
        done = self.gh(*READ)
        self.assertEqual(done.returncode, 0)
        self.assertIn("Title 7", done.stdout)
        self.assertRegex(done.stderr, r"\Agh: pr-chain does not count this call: .+\n\Z")

    def test_a_kit_that_is_broken_stops_nobody(self):
        kit = self.host.home / "kit"
        (kit / "bin").mkdir(parents=True)
        shutil.copy(STAND_IN, kit / "bin")
        for broken in (None, "import nothing_like_this\n", "def (\n", "raise SystemExit('no')\n"):
            if broken:
                (kit / "chain").mkdir(exist_ok=True)
                (kit / "chain" / "github.py").write_text(broken)
            done = self.gh(*READ, script=kit / "bin" / "gh-stand-in")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("Title 7", done.stdout)
            self.assertRegex(done.stderr, r"\Agh: pr-chain does not count this call: .+\n\Z")

    def test_without_a_real_gh_it_says_so(self):
        self.real.unlink()
        done = self.gh("--version", PATH=str(self.host.home / "first"))
        self.assertEqual(done.returncode, 127)
        self.assertIn("gh: command not found", done.stderr)

    def test_the_kit_s_own_call_starts_the_real_gh_and_takes_one_turn(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import config, github\nconfig.configure_standalone()\n"
                "print(config.gh_bin()); print(github.run(['pr', 'view', '7', '--json', 'title']).returncode)")
        p = subprocess.run([sys.executable, "-B", "-c", code, str(ROOT / "chain")], env=self.env, cwd=self.host.home,
                           capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(p.stdout.split()[0], str(self.real), p.stderr)
        self.assertEqual(len(self.rows()), 1)

    def test_a_plain_gh_in_the_settings_is_not_the_stand_in_either(self):
        code = "import sys; sys.path.insert(0, sys.argv[1]); import config; config.CFG.gh = 'gh'; print(config.gh_bin())"
        p = subprocess.run([sys.executable, "-B", "-c", code, str(ROOT / "chain")], env=self.env, capture_output=True, text=True,
                           timeout=60, check=False)
        self.assertEqual(p.stdout.strip(), str(self.real), p.stderr)

    def test_a_caller_that_reads_its_output_is_not_held_up_by_the_note_of_the_end(self):
        began = time.monotonic()
        script = f"for i in 1 2 3; do x=$('{sys.executable}' -B '{STAND_IN}' {' '.join(READ)}) || exit 1; done"
        subprocess.run(["/bin/sh", "-c", script], env=self.env, check=True, timeout=60)
        self.assertLess(time.monotonic() - began, 20)
        self.assertEqual(self.ended(3), ["gh api"] * 3)


if __name__ == "__main__":
    unittest.main()
