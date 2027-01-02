#!/usr/bin/env python3
"""A cancelled macOS CI step must leave no test process behind (#1253).

The runner signals only the step's top process (SIGINT, SIGTERM, then SIGKILL), on macOS never its children.
This runs the real Tests step of ci.yml with the job's real shell and sends those signals the same way.
"""
import os
import re
import shlex
import signal
import subprocess
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def tests_job():
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    return text.split("\n  tests:\n", 1)[1].split("\n  recovery:\n", 1)[0]


def step_run(name):
    block = tests_job().split(f"- name: {name}\n", 1)[1].split("run: |\n", 1)[1]
    lines = []
    for line in block.splitlines():
        if line and not line.startswith(" " * 10):
            break
        lines.append(line)
    return textwrap.dedent("\n".join(lines))


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def until(done, seconds=30):
    end = time.monotonic() + seconds
    while not done():
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


@unittest.skipIf(os.name == "nt", "POSIX signals")
class CancelledStep(unittest.TestCase):
    def run_step(self, script, body):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "chain/tests").mkdir(parents=True)
            pidfile = work / "pid"
            (work / "chain/tests/test_stand_in.py").write_text(body.format(pid=str(pidfile)))
            (work / "step.sh").write_text(script)
            # `bash -e {0}` is the runner's own default when a job names no shell.
            shell = re.search(r"^\s+shell: (.+\{0\})$", tests_job(), re.M)
            argv = shlex.split(shell.group(1) if shell else "bash -e {0}")
            argv = [str(work / "step.sh") if a == "{0}" else str(ROOT / a) if a.startswith(".github/") else a
                    for a in argv]
            env = dict(os.environ, RUNNER_TEMP=tmp, SELF_HOSTED="true")
            proc = subprocess.Popen(argv, cwd=work, env=env, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                self.check(proc, pidfile)
            finally:
                if pidfile.exists() and pidfile.read_text():
                    try:
                        os.kill(int(pidfile.read_text()), signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                if proc.poll() is None:
                    proc.kill()
                proc.wait()

    def check(self, proc, pidfile):
        self.assertTrue(until(lambda: pidfile.exists() and pidfile.read_text()), "the stand-in test did not start")
        pid = int(pidfile.read_text())
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
            if proc.poll() is not None:
                break
            proc.send_signal(sig)
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                pass
        self.assertTrue(until(lambda: not alive(pid), 10), "the test process outlived its cancelled step")

    def test_cancelled_tests_step_leaves_no_test_running(self):
        self.run_step(step_run("Tests"),
                      "import os, time\nopen({pid!r}, 'w').write(str(os.getpid()))\ntime.sleep(120)\n")

    def test_cancelled_tests_step_stops_descendant_in_own_session(self):
        self.run_step(step_run("Tests"),
                      "import subprocess, sys, time\n"
                      "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True)\n"
                      "open({pid!r}, 'w').write(str(child.pid))\n"
                      "time.sleep(120)\n")

    def test_step_exit_code_is_kept(self):
        for code in (0, 3):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as tmp:
                script = Path(tmp) / "step.sh"
                script.write_text(f"exit {code}\n")
                shell = re.search(r"^\s+shell: (.+\{0\})$", tests_job(), re.M)
                argv = shlex.split(shell.group(1) if shell else "bash -e {0}")
                argv = [str(script) if a == "{0}" else a for a in argv]
                self.assertEqual(subprocess.run(argv, cwd=ROOT, capture_output=True).returncode, code)


if __name__ == "__main__":
    unittest.main()
