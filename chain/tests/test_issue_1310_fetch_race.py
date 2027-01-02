"""Two runs that fetch the same branch in the shared checkout: the one that lost the race fetches again (#1310)."""
import fixture_config  # noqa: I001
import importlib
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = tempfile.TemporaryDirectory(prefix="fetch-race-")
TMP = Path(SCRATCH.name).resolve()
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
os.environ["XDG_STATE_HOME"] = str(TMP / "state")
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "chain"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
loader = importlib.machinery.SourceFileLoader("fetch_race_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
slots = importlib.import_module("test_issue_496_host_check_slots")

LOST = ("error: cannot lock ref 'refs/remotes/origin/main': is at 9658a00f but expected 0e4f62d3\n"
        "From example.com:o/r\n ! 0e4f62d3..9658a00f  main -> origin/main  (unable to update local ref)\n")
INFO = {"number": 7, "isCrossRepository": False, "headRefName": "topic"}


class FetchRace(unittest.TestCase):
    def setUp(self):
        self.pauses = []
        self.on_pause(self.pauses.append)

    def on_pause(self, call):
        """Stand in for the pause of git_fetch alone: on Linux, subprocess sleeps through the same time module."""
        pause = patch.object(pc.procs, "time", SimpleNamespace(sleep=call))
        pause.start()
        self.addCleanup(pause.stop)

    def answers(self, *errors):
        """git answers each fetch with the next error; "" is a fetch that works. Returns the list of fetches."""
        left, fetches = list(errors), []

        def spawn(cmd, **_):
            if "fetch" not in cmd:
                return subprocess.CompletedProcess(cmd, 0, "main-commit\n", "")
            fetches.append(cmd)
            error = left.pop(0)
            return subprocess.CompletedProcess(cmd, 1 if error else 0, "", error)

        stand_in = patch.object(pc, "_spawn", spawn)
        stand_in.start()
        self.addCleanup(stand_in.stop)
        return fetches

    def test_a_lost_race_is_fetched_again_and_the_run_goes_on(self):
        fetches = self.answers(LOST, "")
        self.assertEqual(pc.fetch(INFO), "main-commit")
        self.assertEqual(len(fetches), 2)
        self.assertEqual(fetches[0], fetches[1])
        self.assertEqual(self.pauses, [1])

    def test_three_refusals_end_as_before(self):
        fetches = self.answers(LOST, LOST, LOST)
        with self.assertRaisesRegex(RuntimeError, "cannot lock ref"):
            pc.fetch(INFO)
        self.assertEqual(len(fetches), 3)

    def test_another_error_gets_one_try(self):
        fetches = self.answers("ssh: Could not resolve hostname example.com\n")
        with self.assertRaisesRegex(RuntimeError, "Could not resolve hostname"):
            pc.fetch(INFO)
        self.assertEqual(len(fetches), 1)
        self.assertEqual(self.pauses, [])

    def test_only_a_fetch_is_repeated(self):
        """An update-ref names the commit it expects: a refusal there is an answer, not bad luck."""
        calls = []

        def spawn(cmd, **_):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 128, "", LOST)

        with patch.object(pc, "_spawn", spawn):
            self.assertEqual(pc.sh("git", "-C", "/repo", "update-ref", "refs/heads/fetch", "new", "old").returncode, 128)
        self.assertEqual(len(calls), 1)

    def test_git_itself_refuses_and_then_fetches(self):
        up, work = TMP / "up", TMP / "work-copy"
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", "-b", pc.CFG.branch, str(up)], check=True)
        subprocess.run([*git, "-C", str(up), "commit", "-q", "--allow-empty", "-m", "one"], check=True)
        subprocess.run(["git", "-C", str(up), "branch", "topic"], check=True)
        subprocess.run(["git", "clone", "-q", str(up), str(work)], check=True)
        subprocess.run([*git, "-C", str(up), "commit", "-q", "--allow-empty", "-m", "two"], check=True)
        new = subprocess.run(["git", "-C", str(up), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        other_run = work / f".git/refs/remotes/origin/{pc.CFG.branch}.lock"
        other_run.touch()
        self.on_pause(lambda _: other_run.unlink())
        with patch.object(pc, "CHECKOUT", work):
            self.assertEqual(pc.fetch(INFO), new)


class FoldRace(unittest.TestCase):
    def test_the_fold_fetches_again_too(self):
        tmp = TMP / "fold"
        (tmp / "slots").mkdir(parents=True)
        argv, env = slots._fold_repo(tmp, "race", ["python", "-c", "pass"], 120, tmp / "slots")
        lost_once = tmp / "lost-once"
        git = Path(env["PATH"].split(os.pathsep)[0]) / "git"
        git.write_text(f'#!/bin/sh\nif [ "$1" = fetch ] && [ ! -e "{lost_once}" ]; then\n  touch "{lost_once}"\n'
                       f"  cat >&2 <<'LOST'\n{LOST}LOST\n  exit 1\nfi\nexec \"{shutil.which('git')}\" \"$@\"\n")
        git.chmod(0o755)
        done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=120)
        self.assertTrue(lost_once.exists())
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('"new"', done.stdout)


if __name__ == "__main__":
    unittest.main()
