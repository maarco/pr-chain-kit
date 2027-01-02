#!/usr/bin/env python3
"""A cancelled macOS CI step must leave no test process behind (#1253).

The runner signals only the step's top process (SIGINT, SIGTERM, then SIGKILL), on macOS never its children.
This runs the real Tests step of ci.yml with the job's real shell and sends those signals the same way.
"""
import os
import re
import shlex
import signal
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def tests_job():
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    return text.split("\n  tests:\n", 1)[1].split("\n  recovery:\n", 1)[0]


def recovery_job():
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    return text.split("\n  recovery:\n", 1)[1].split("\n  package:\n", 1)[0]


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

    def test_cancelled_recovery_xargs_step_stops_test_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pidfile = work / "pid"
            step = work / "step.sh"
            child = (
                "import os, time\n"
                f"open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
                "time.sleep(120)\n"
            )
            command = f"{shlex.quote(sys.executable)} -c {shlex.quote(child)}"
            step.write_text("printf 'one\\n' | xargs -P 1 -I{} sh -c "
                            f"{shlex.quote(command)} _ {{}}\n")
            shell = re.search(r"^\s+shell: (.+\{0\})$", recovery_job(), re.M)
            argv = shlex.split(shell.group(1) if shell else "bash -e {0}")
            argv = [str(step) if a == "{0}" else str(ROOT / a) if a.startswith(".github/") else a
                    for a in argv]
            env = dict(os.environ, RUNNER_TEMP=tmp)
            proc = subprocess.Popen(argv, cwd=work, env=env, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
            pid = None
            try:
                self.assertTrue(until(lambda: pidfile.exists() and pidfile.read_text()),
                                "the stand-in recovery test did not start")
                pid = int(pidfile.read_text())
                for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
                    if proc.poll() is not None:
                        break
                    proc.send_signal(sig)
                    try:
                        proc.wait(5)
                    except subprocess.TimeoutExpired:
                        pass
                self.assertTrue(until(lambda: not alive(pid), 10),
                                "the recovery xargs child outlived its cancelled step")
            finally:
                if pid is not None and alive(pid):
                    os.kill(pid, signal.SIGKILL)
                if proc.poll() is None:
                    proc.kill()
                proc.wait()

    def test_cancelled_tests_step_stops_descendant_in_own_session(self):
        self.run_step(step_run("Tests"),
                      "import subprocess, sys, time\n"
                      "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True)\n"
                      "open({pid!r}, 'w').write(str(child.pid))\n"
                      "time.sleep(120)\n")

    def test_cancelled_tests_step_stops_orphaned_descendant(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pidfile = work / "pids"
            step = work / "step.sh"
            test_code = (
                "import os, subprocess, sys\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], "
                "start_new_session=True)\n"
                f"open({str(pidfile)!r}, 'w').write(f'{{os.getpid()}} {{child.pid}}')\n"
            )
            step.write_text(
                f"{shlex.quote(sys.executable)} -c {shlex.quote(test_code)}\n"
                "sleep 120\n"
            )
            shell = re.search(r"^\s+shell: (.+\{0\})$", tests_job(), re.M)
            argv = shlex.split(shell.group(1) if shell else "bash -e {0}")
            argv = [str(step) if a == "{0}" else str(ROOT / a) if a.startswith(".github/") else a
                    for a in argv]
            env = dict(os.environ, RUNNER_TEMP=tmp, SELF_HOSTED="true")
            proc = subprocess.Popen(argv, cwd=work, env=env, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
            parent = child = None
            try:
                self.assertTrue(until(lambda: pidfile.exists() and pidfile.read_text()),
                                "the stand-in test did not start")
                parent, child = map(int, pidfile.read_text().split())
                self.assertTrue(until(lambda: not alive(parent)), "the stand-in test parent did not exit")
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=5)
                self.assertTrue(until(lambda: not alive(child), 10),
                                "the orphaned test descendant outlived its cancelled step")
            finally:
                for pid in (parent, child):
                    if pid is not None and alive(pid):
                        os.kill(pid, signal.SIGKILL)
                if proc.poll() is None:
                    proc.kill()
                proc.wait()

    def test_cancelled_tests_step_stops_descendant_spawned_during_process_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            bindir = work / "bin"
            bindir.mkdir()
            snapshot = work / "snapshot"
            trigger = work / "trigger"
            ready = work / "ready"
            pidfile = work / "pid"
            real = {name: shutil.which(name) for name in ("awk", "touch", "sleep", "cat")}
            self.assertTrue(all(real.values()), "the process-scan stand-ins need standard shell tools")
            fake_awk = bindir / "awk"
            fake_awk.write_text(
                "#!/bin/sh\n"
                f"{real['awk']} \"$@\" > {shlex.quote(str(snapshot))}\n"
                f"{real['touch']} {shlex.quote(str(trigger))}\n"
                f"{real['sleep']} 0.4\n"
                f"{real['cat']} {shlex.quote(str(snapshot))}\n"
            )
            fake_awk.chmod(0o755)
            step = work / "step.sh"
            script = (
                "import pathlib, subprocess, sys, time\n"
                f"trigger = pathlib.Path({str(trigger)!r})\n"
                f"ready = pathlib.Path({str(ready)!r})\n"
                f"pidfile = pathlib.Path({str(pidfile)!r})\n"
                "ready.touch()\n"
                "while not trigger.exists(): time.sleep(0.005)\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
                "start_new_session=True)\n"
                "pidfile.write_text(str(child.pid))\n"
                "time.sleep(60)\n"
            )
            step.write_text(f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}\n")
            env = dict(os.environ, PATH=f"{bindir}:/usr/bin:/bin")
            proc = subprocess.Popen(
                ["/bin/bash", str(ROOT / ".github/run-step.sh"), str(step)],
                cwd=ROOT,
                env=env,
                start_new_session=True,
            )
            child_pid = None
            try:
                self.assertTrue(until(lambda: ready.exists(), 5), "the stand-in test did not start")
                proc.send_signal(signal.SIGTERM)
                self.assertTrue(until(lambda: pidfile.exists(), 5), "the stand-in did not create its detached child")
                child_pid = int(pidfile.read_text())
                proc.wait(timeout=15)
                self.assertTrue(until(lambda: not alive(child_pid), 2), "the detached child outlived cancellation")
            finally:
                if child_pid is not None and alive(child_pid):
                    os.kill(child_pid, signal.SIGKILL)
                if proc.poll() is None:
                    proc.kill()
                proc.wait()

    def test_cancelled_tests_step_stops_child_spawned_by_orphan_during_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            bindir = work / "bin"
            bindir.mkdir()
            snapshot = work / "snapshot"
            fresh = work / "fresh"
            trigger = work / "trigger"
            childfile = work / "child"
            workerfile = work / "worker"
            launcherfile = work / "launcher"
            real_tools = {name: shutil.which(name) for name in ("ps", "touch", "sleep", "cat")}
            self.assertTrue(all(real_tools.values()), "the process-scan stand-ins need standard shell tools")
            fake_ps = bindir / "ps"
            fake_ps.write_text(
                "#!/bin/sh\n"
                'case "$*" in *eww*)\n'
                f'if [ ! -e {shlex.quote(str(trigger))} ]; then\n'
                f'  {shlex.quote(real_tools["ps"])} "$@" > {shlex.quote(str(snapshot))}\n'
                f'  {shlex.quote(real_tools["touch"])} {shlex.quote(str(trigger))}\n'
                f'  {shlex.quote(real_tools["sleep"])} 0.4\n'
                f'  {shlex.quote(real_tools["cat"])} {shlex.quote(str(snapshot))}\n'
                "else\n"
                f'  {shlex.quote(real_tools["ps"])} "$@" > {shlex.quote(str(fresh))}\n'
                f'  {shlex.quote(real_tools["sleep"])} 0.4\n'
                f'  {shlex.quote(real_tools["cat"])} {shlex.quote(str(fresh))}\n'
                "fi;;\n"
                f'*) exec {shlex.quote(real_tools["ps"])} "$@";;\n'
                "esac\n"
            )
            fake_ps.chmod(0o755)
            worker_code = (
                "import os, pathlib, subprocess, sys, time\n"
                f"trigger = pathlib.Path({str(trigger)!r})\n"
                f"childfile = pathlib.Path({str(childfile)!r})\n"
                "while not trigger.exists():\n"
                "    time.sleep(0.002)\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
                "start_new_session=True)\n"
                "childfile.write_text(str(child.pid))\n"
                "os._exit(0)\n"
            )
            launcher_code = (
                "import os, pathlib, subprocess, sys\n"
                f"worker = subprocess.Popen([sys.executable, '-c', {worker_code!r}], start_new_session=True)\n"
                f"pathlib.Path({str(workerfile)!r}).write_text(str(worker.pid))\n"
                f"pathlib.Path({str(launcherfile)!r}).write_text(str(os.getpid()))\n"
            )
            step = work / "step.sh"
            step.write_text(f"{shlex.quote(sys.executable)} -c {shlex.quote(launcher_code)}\nsleep 60\n")
            env = dict(os.environ, PATH=f"{bindir}:/usr/bin:/bin")
            proc = subprocess.Popen(
                ["/bin/bash", str(ROOT / ".github/run-step.sh"), str(step)],
                cwd=ROOT,
                env=env,
                start_new_session=True,
            )
            child_pid = None
            try:
                self.assertTrue(until(lambda: launcherfile.exists()), "the stand-in launcher did not start")
                self.assertTrue(until(lambda: workerfile.exists()), "the detached stand-in did not start")
                self.assertTrue(
                    until(lambda: not alive(int(launcherfile.read_text()))),
                    "the launcher did not exit before cancellation",
                )
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=15)
                self.assertTrue(until(childfile.exists), "the orphan did not spawn its detached child during scan")
                child_pid = int(childfile.read_text())
                worker_pid = int(workerfile.read_text())
                self.assertIn(str(worker_pid), snapshot.read_text(), "the environment snapshot missed the orphan")

                def child_stopped():
                    state = subprocess.run(
                        [real_tools["ps"], "-o", "stat=", "-p", str(child_pid)],
                        capture_output=True,
                        text=True,
                        check=False,
                    ).stdout.strip()
                    return not state or state.startswith("Z")

                self.assertTrue(
                    until(child_stopped, 10),
                    "the detached child spawned by an orphaned test process outlived cancellation",
                )
            finally:
                trigger.touch()
                for pidfile in (childfile, workerfile, launcherfile):
                    if pidfile.exists():
                        try:
                            os.kill(int(pidfile.read_text()), signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                if proc.poll() is None:
                    proc.kill()
                proc.wait()

    def test_step_exit_code_is_kept(self):
        for code in (0, 3):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as tmp:
                script = Path(tmp) / "step.sh"
                script.write_text(f"exit {code}\n")
                shell = re.search(r"^\s+shell: (.+\{0\})$", tests_job(), re.M)
                argv = shlex.split(shell.group(1) if shell else "bash -e {0}")
                argv = [str(script) if a == "{0}" else a for a in argv]
                self.assertEqual(subprocess.run(argv, cwd=ROOT, capture_output=True).returncode, code)

    def test_step_pipeline_failure_is_not_masked(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "step.sh"
            script.write_text("false | true\n")
            shell = re.search(r"^\s+shell: (.+\{0\})$", tests_job(), re.M)
            argv = shlex.split(shell.group(1) if shell else "bash --noprofile --norc -e -o pipefail {0}")
            argv = [str(script) if a == "{0}" else a for a in argv]
            result = subprocess.run(argv, cwd=ROOT, capture_output=True)
            self.assertEqual(result.returncode, 1, "the step shell masked a failed pipeline command")


if __name__ == "__main__":
    unittest.main()
