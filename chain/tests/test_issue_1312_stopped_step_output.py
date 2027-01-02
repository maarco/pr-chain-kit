"""A step that reaches its time limit leaves the last lines it wrote in the log (#1312)."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = tempfile.TemporaryDirectory(prefix="stopped-step-")
TMP = Path(SCRATCH.name)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
os.environ["XDG_STATE_HOME"] = str(TMP / "state")
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "chain"))
loader = importlib.machinery.SourceFileLoader("stopped_step_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

LIMIT = 4  # seconds; enough for a shell to write its lines on a busy computer


class StoppedStep(unittest.TestCase):
    def stop(self, *cmd):
        """Let the time limit stop cmd. Returns what the caller sees and what the log holds."""
        logs = []
        with patch.object(pc, "log", logs.append), self.assertRaises(RuntimeError) as caught:
            pc._spawn(list(cmd), timeout=LIMIT)
        return str(caught.exception), "\n".join(logs)

    def test_the_last_lines_are_in_the_log_and_not_in_the_error(self):
        script = "echo waiting for a test place; echo a warning >&2; sleep 60"
        error, logged = self.stop("sh", "-c", script)
        self.assertEqual(error, f"sh -c {script}: timed out after {LIMIT} s")
        self.assertIn("waiting for a test place", logged.split("before the stop:", 1)[1])
        self.assertIn("a warning", logged)

    def test_a_step_that_wrote_nothing_adds_no_log_line(self):
        self.assertEqual(self.stop("sh", "-c", "sleep 60")[1], "")

    def test_only_the_end_of_a_long_output_is_kept(self):
        _, logged = self.stop("sh", "-c", "i=0; while [ $i -lt 50 ]; do echo line-$i-end; i=$((i+1)); done; sleep 60")
        self.assertIn("line-49-end", logged)
        self.assertIn("line-30-end", logged)
        self.assertNotIn("line-29-end", logged)
        _, logged = self.stop("sh", "-c", "printf 'x%.0s' $(seq 1 5000); echo; echo last; sleep 60")
        self.assertIn("last", logged)
        self.assertLess(len(logged), 2300)

    def test_an_output_line_cannot_look_like_a_log_line(self):
        _, logged = self.stop("sh", "-c", "echo '[01:02:03] #7 MERGED: no'; sleep 60")
        self.assertFalse([line for line in logged.splitlines() if line.startswith("[01:02:03]")])
        self.assertIn("#7 MERGED", logged)

    def test_no_token_reaches_the_log(self):
        token = "ghp_" + "a1B2c3D4e5" * 4
        written = TMP / "written"
        # The second text is so long that the cut at the front would leave half a token if it came first.
        for text, kept in ((f"from https://x:{token}@example.test/r\nafter", "after"), (token + " y" * 990, " y y"),
                           ("from https://user:hunter2-opaque@example.test/r", "example.test/r")):
            with self.subTest(text[:40]):
                written.write_text(text)
                _, logged = self.stop("sh", "-c", f"cat {written}; sleep 60")
                self.assertIn(kept, logged)
                self.assertNotIn(token[-12:], logged)
                self.assertNotIn("hunter2-opaque", logged)

    def test_the_output_of_gh_and_git_is_never_logged(self):
        for name in ("gh", "git"):
            with self.subTest(name):
                program = TMP / name
                program.write_text("#!/bin/sh\necho an-opaque-credential\nsleep 60\n")
                program.chmod(0o755)
                error, logged = self.stop(str(program), "auth", "token")
                self.assertIn(f"timed out after {LIMIT} s", error)
                self.assertEqual(logged, "")

    def test_an_escaped_child_with_the_pipe_open_does_not_block(self):
        pid_file = TMP / "escaped.pid"
        code = ("import subprocess, sys, time; p = subprocess.Popen(['sleep', '120'], start_new_session=True); "
                f"open({str(pid_file)!r}, 'w').write(str(p.pid)); print('child escaped', flush=True); time.sleep(120)")
        self.addCleanup(lambda: pid_file.exists() and os.kill(int(pid_file.read_text()), signal.SIGKILL))
        started = time.monotonic()
        with patch.object(sys.modules[__name__], "LIMIT", 10):
            error, logged = self.stop(sys.executable, "-c", code)
        self.assertIn("timed out after 10 s", error)
        self.assertIn("child escaped", logged)
        self.assertLess(time.monotonic() - started, 30)


class FoldOutput(unittest.TestCase):
    def test_a_line_of_the_fold_reaches_the_pipe_while_it_still_runs(self):
        home = TMP / "fold"
        up, seed, train, tools = home / "up.git", home / "seed", home / "train", home / "bin"
        tools.mkdir(parents=True)
        env = {**os.environ, "HOME": str(home), **{f"GIT_{who}_{what}": "t@t" for who in ("AUTHOR", "COMMITTER")
                                                   for what in ("NAME", "EMAIL")}}

        def git(*args, cwd=seed):
            return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()

        git("init", "-q", "--bare", "-b", "main", str(up), cwd=home)
        git("clone", "-q", str(up), str(seed), cwd=home)
        git("switch", "-q", "-C", "main")
        for name, ref in (("base.txt", "main"), ("change.py", "refs/heads/change")):
            (seed / name).write_text("value = 1\n")
            git("add", "-A")
            git("commit", "-q", "-m", name)
            git("push", "-q", "origin", f"HEAD:{ref}")
        git("clone", "-q", str(up), str(train), cwd=home)
        (tools / "gh").write_text('#!/bin/sh\ncat "$GH_STUB"\n')
        (tools / "gh").chmod(0o755)
        (home / "pr.json").write_text(json.dumps({
            "headRefName": "change", "headRefOid": git("rev-parse", "HEAD"), "state": "OPEN", "baseRefName": "main",
            "closingIssuesReferences": []}))
        started, release = home / "started", home / "release"
        os.mkfifo(started)
        os.mkfifo(release)
        settings = {"repo": {"slug": "o/r", "default_branch": "main", "checkout": str(train), "import_guard": ""},
                    "changelog": {"forbidden": ["CHANGELOG.md"], "fragment_dir": ""},
                    "merge_checks": [{"name": "waits", "match": ["*.py"],
                                      "cmd": ["sh", "-c", f"echo go > {started}; cat {release}"]}]}
        fold = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "agent-kit/land/fold.py"), "1312"], stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, start_new_session=True,
            env={**env, "PATH": f"{tools}:{os.environ['PATH']}", "GH_STUB": str(home / "pr.json"), "GH_TOKEN": "stand-in",
                 "PR_CHAIN_CONFIG": fixture_config.make(settings), "KIT_TRAIN": str(train), "KIT_REPO": "o/r",
                 "KIT_PYTHON": sys.executable, "PR_CHAIN_CHECK_SLOT_DIR": str(home / "slots")})

        def stop():
            if fold.poll() is None:
                os.killpg(fold.pid, signal.SIGKILL)
            fold.wait()
            fold.stdout.close()

        self.addCleanup(stop)
        fd = os.open(started, os.O_RDWR)  # does not wait for the other end, so a fold that fails early cannot hang this test
        self.addCleanup(os.close, fd)
        self.assertTrue(select.select([fd], [], [], 120)[0], "the check never started")
        # The fold now waits for its check. What it printed before that must be in the pipe already.
        self.assertTrue(select.select([fold.stdout], [], [], 0)[0], "the fold keeps its lines in its own buffer")
        self.assertIn("#1312 already contains origin/main", fold.stdout.readline())
        release.write_text("done\n")
        self.assertEqual(fold.wait(timeout=120), 0)


if __name__ == "__main__":
    unittest.main()
