"""A merge test that main also fails on this host is left to required CI; no fixer gets it (#781)."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
FOLD = ROOT / "agent-kit/land/fold.py"
HANG = 300  # seconds: only a hang reaches it, also on a busy computer
# Every run writes the text of the file it ran, so a test sees which version ran and how often.
LOGGED = "import os, sys, time\nopen(os.environ['RUN_LOG'], 'a').write({name!r} + '\\n')\n{end}\n"


def script(name, end):
    return LOGGED.format(name=name, end=end)


class FoldMainRed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                    "GIT_COMMITTER_EMAIL": "t@t", "HOME": str(self.tmp)}
        self.seed, self.train = self.tmp / "seed", self.tmp / "train"
        self.log, self.out = self.tmp / "runs", self.tmp / "fold-output"

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.seed, env=self.env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, name, files):
        for rel, text in files.items():
            (self.seed / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.seed / rel).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", name)
        self.git("push", "-q", "origin", "HEAD")
        return self.git("rev-parse", "HEAD")

    def fold(self, base, change, timeout=20, output_path=None):
        """main holds `base`, the pull request changes it to `change`, and main moved on since."""
        up = self.tmp / "up.git"
        self.git("init", "-q", "--bare", "-b", "main", str(up), cwd=self.tmp)
        self.git("clone", "-q", str(up), str(self.seed), cwd=self.tmp)
        self.git("checkout", "-q", "-b", "main")
        self.commit("base", {"README.md": "x\n", **base})
        self.git("checkout", "-q", "-b", "feature")
        head = self.commit("feature", change)
        self.git("checkout", "-q", "main")
        self.main = self.commit("main moves on", {"other.txt": "y\n"})
        self.git("clone", "-q", str(up), str(self.train), cwd=self.tmp)
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin/gh"
        gh.write_text('#!/bin/sh\ncat "$GH_STUB"\n')
        gh.chmod(0o755)
        stub = self.tmp / "pr.json"
        stub.write_text(json.dumps({"headRefName": "feature", "headRefOid": head, "state": "OPEN",
                                    "baseRefName": "main", "closingIssuesReferences": []}))
        settings = json.loads(Path(fixture_config.__file__).with_name("test-settings.json").read_text())
        settings["repo"].update(slug="o/r", default_branch="main", checkout=str(self.train), import_guard="")
        settings["changelog"] = {"forbidden": ["CHANGELOG.md"], "fragment_dir": ""}
        settings["merge_checks"] = [{"name": "python-suite", "match": ["*.py"],
                                     "cmd": ["python", "-B", "{files}"], "timeout": timeout}]
        output_path = output_path or self.out
        with output_path.open("w") as out:  # a file, so that a test can read the output while the fold runs
            r = subprocess.run(
                [sys.executable, "-B", str(FOLD), "781", "--push"], check=False, stdout=out, stderr=subprocess.PIPE,
                text=True,
                env={**self.env, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "GH_STUB": str(stub),
                     "PR_CHAIN_CONFIG": fixture_config.make(settings), "KIT_TRAIN": str(self.train), "KIT_REPO": "o/r",
                     "KIT_PYTHON": sys.executable, "RUN_LOG": str(self.log)})
        r.stdout = output_path.read_text()
        return r

    def events(self, result, stage):
        rows = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"stage"')]
        return [row for row in rows if row["stage"] == stage]

    def runs(self):
        return self.log.read_text().split()

    def pushed(self):
        return self.git("rev-parse", "refs/heads/feature", cwd=self.tmp / "up.git")

    def test_a_test_that_main_also_fails_is_left_to_ci(self):
        r = self.fold({"tests/test_a.py": script("main", "sys.exit(7)")},
                      {"tests/test_a.py": script("feature", "sys.exit(7)")})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.runs(), ["feature", "feature", "main"])
        self.assertEqual(self.events(r, "fold-test-result"), [])
        (event,) = self.events(r, "fold-main-red")
        self.assertEqual((event["test"], event["main"]), ("tests/test_a.py", "exit 7"))
        # What was pushed is the merge, and the folder stands on it again after main was tried.
        self.assertEqual(self.pushed(), self.git("rev-parse", "HEAD", cwd=self.train))
        self.assertEqual(self.git("rev-parse", "HEAD^2", cwd=self.train), self.main)
        self.assertEqual(self.git("status", "--porcelain", cwd=self.train), "")

    def test_a_test_that_only_the_pull_request_fails_reaches_the_fixer(self):
        r = self.fold({"tests/test_a.py": script("main", "sys.exit(0)")},
                      {"tests/test_a.py": script("feature", "sys.exit(7)")})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(self.runs(), ["feature", "feature", "main"])
        self.assertEqual([e["result"] for e in self.events(r, "fold-test-result")], ["failed"])
        self.assertEqual(self.events(r, "fold-main-red"), [])

    def test_a_new_failing_test_reaches_the_fixer(self):
        r = self.fold({}, {"tests/test_a.py": script("feature", "sys.exit(7)")})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(self.runs(), ["feature", "feature"])

    def test_a_timeout_is_compared_with_main_before_a_second_long_run(self):
        r = self.fold({"tests/test_a.py": script("main", "time.sleep(60)")},
                      {"tests/test_a.py": script("feature", "time.sleep(60)")}, timeout=2)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.runs(), ["feature", "main"])
        self.assertEqual(self.events(r, "fold-main-red")[0]["main"], "timed out after 2 s")

    def test_main_comparison_waits_for_host_check_slot(self):
        """Another process takes the only slot before the comparison with main. Every step waits for the one before it."""
        slot_dir, wrapper = self.tmp / "check-slots", self.tmp / "git-wrapper"
        slot_dir.mkdir()
        wrapper.mkdir()
        gate, acquired, release = (self.tmp / name for name in ("gate", "acquired", "release"))
        self.env.update(PR_CHAIN_CHECK_SLOT_DIR=str(slot_dir), PR_CHAIN_CHECK_SLOTS="1", HOLDER_RELEASE=str(release))
        # The fold asks git for main's copy of the test after it gave the slot back: there the holder takes it.
        git = wrapper / "git"
        git.write_text(f"""#!/bin/sh
if [ "$1 $2" = "cat-file -e" ]; then
    touch "{gate}"
    while [ ! -e "{acquired}" ] && [ ! -e "{release}" ]; do sleep 0.05; done
fi
exec "{shutil.which("git")}" "$@"
""")
        git.chmod(0o755)
        holder = subprocess.Popen([sys.executable, "-B", "-c", f"""import fcntl, time
from pathlib import Path
gate, acquired, release = Path({str(gate)!r}), Path({str(acquired)!r}), Path({str(release)!r})
while not gate.exists() and not release.exists():
    time.sleep(0.01)
with open({str(slot_dir / "slot-1.lock")!r}, "a+") as slot:
    fcntl.flock(slot, fcntl.LOCK_EX)
    acquired.touch()
    while not release.exists():
        time.sleep(0.01)
"""])
        results = []
        output_path = self.tmp / "fold-output"
        only_after_release = "sys.exit(7 if os.path.exists(os.environ['HOLDER_RELEASE']) else 8)"

        def run_fold():
            with mock.patch.dict(os.environ, PATH=f"{wrapper}:{os.environ['PATH']}"):
                results.append(self.fold({"tests/test_a.py": script("main", only_after_release)},
                                         {"tests/test_a.py": script("feature", "sys.exit(7)")}, timeout=HANG,
                                         output_path=output_path))

        fold_thread = threading.Thread(target=run_fold)

        def cleanup():
            release.touch()
            fold_thread.join(timeout=HANG)
            holder.wait(timeout=HANG)

        self.addCleanup(cleanup)
        fold_thread.start()
        waiting, deadline = "python-suite: waiting for host check slot(s) 1/1", time.monotonic() + HANG
        while not (output_path.exists() and waiting in output_path.read_text()):
            self.assertTrue(fold_thread.is_alive(), f"the fold ended without waiting for the slot: {results}")
            self.assertLess(time.monotonic(), deadline, "the fold neither waited for the slot nor ended")
            time.sleep(0.01)
        self.assertTrue(acquired.exists())
        self.assertEqual(self.runs(), ["feature", "feature"], "main ran while the other process held the slot")
        release.touch()
        fold_thread.join(timeout=HANG)
        self.assertFalse(fold_thread.is_alive(), "the fold did not resume after the slot was released")
        (r,) = results
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(waiting, r.stdout)
        self.assertEqual(self.runs(), ["feature", "feature", "main"])
        (event,) = self.events(r, "fold-main-red")
        self.assertEqual((event["test"], event["main"]), ("tests/test_a.py", "exit 7"))

    def test_budget_exhaustion_after_main_timeout_defers_remaining_tests_to_ci(self):
        r = self.fold({"tests/test_a.py": script("main", "time.sleep(60)")},
                      {"tests/test_a.py": script("feature", "time.sleep(60)"),
                       "tests/test_b.py": script("b", "sys.exit(9)")}, timeout=1)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.runs(), ["feature", "main"])
        self.assertIn("remaining changed tests deferred to CI", r.stdout)
        self.assertEqual(self.events(r, "fold-test-result"), [])

    def test_the_tests_after_it_still_run(self):
        r = self.fold({"tests/test_a.py": script("main", "sys.exit(7)")},
                      {"tests/test_a.py": script("feature", "sys.exit(7)"),
                       "tests/test_b.py": script("b", "sys.exit(9)")})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual([e["test"] for e in self.events(r, "fold-test-result")], ["tests/test_b.py"])


class Record(unittest.TestCase):
    def test_the_ledger_names_the_test(self):
        with tempfile.TemporaryDirectory() as work:
            os.environ["PR_CHAIN_CONFIG"], os.environ["KIT_WORK"] = fixture_config.path(), work
            loader = importlib.machinery.SourceFileLoader("pc_781", str(ROOT / "bin/pr-chain"))
            pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
            loader.exec_module(pc)
            rows, calls = [], []
            pc.ledger, pc.sh = lambda **row: rows.append(row), lambda *a, **k: calls.append(a)
            event = {"test": "tests/test_a.py", "first": "FAILED", "main": "exit 7"}
            pc.record_fold_flakes(7, "\n".join((
                json.dumps({"stage": "fold-main-red", **event}),
                json.dumps({"pr": "7", "branch": "b", "old": "o", "base": "m", "new": "n"}))))
            self.assertEqual(rows, [{"pr": 7, "stage": "fold-main-red", **event}])
            self.assertEqual(calls, [], "no issue: required CI judges the test")

    def test_python_suite_outer_timeout_reserves_the_main_comparison(self):
        with tempfile.TemporaryDirectory() as work:
            os.environ["PR_CHAIN_CONFIG"], os.environ["KIT_WORK"] = fixture_config.path(), work
            loader = importlib.machinery.SourceFileLoader("pc_781_timeout", str(ROOT / "bin/pr-chain"))
            pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
            loader.exec_module(pc)
            pc.CFG.merge_checks = [{"name": "python-suite", "timeout": 1800}]
            self.assertEqual(pc.fold_timeout(), 5520)


if __name__ == "__main__":
    unittest.main()
