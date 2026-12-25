"""A merge test that main also fails on this host is left to required CI; no fixer gets it (#781)."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
FOLD = ROOT / "agent-kit/land/fold.py"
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
        self.log = self.tmp / "runs"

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
        command = [sys.executable, "-B", str(FOLD), "781", "--push"]
        env = {**self.env, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "GH_STUB": str(stub),
               "PR_CHAIN_CONFIG": fixture_config.make(settings), "KIT_TRAIN": str(self.train), "KIT_REPO": "o/r",
               "KIT_PYTHON": sys.executable, "RUN_LOG": str(self.log)}
        if output_path is None:
            return subprocess.run(command, check=False, capture_output=True, text=True, env=env)
        with output_path.open("w") as output:
            result = subprocess.run(command, check=False, stdout=output, stderr=subprocess.STDOUT, text=True, env=env)
        result.stdout = output_path.read_text()
        result.stderr = ""
        return result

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
        slot_dir = self.tmp / "check-slots"
        slot_dir.mkdir()
        paths = {name: str(self.tmp / name.lower()) for name in
                 ("HOLDER_GATE", "HOLDER_READY", "HOLDER_ACQUIRED", "HOLDER_RELEASE")}
        self.env.update(PR_CHAIN_CHECK_SLOT_DIR=str(slot_dir), PR_CHAIN_CHECK_SLOTS="1", **paths)
        holder_script = self.tmp / "hold_check_slot.py"
        holder_script.write_text(
            "import fcntl\n"
            "import os\n"
            "import time\n"
            "from pathlib import Path\n\n"
            'directory = Path(os.environ["PR_CHAIN_CHECK_SLOT_DIR"])\n'
            'gate = Path(os.environ["HOLDER_GATE"])\n'
            'ready = Path(os.environ["HOLDER_READY"])\n'
            'acquired = Path(os.environ["HOLDER_ACQUIRED"])\n'
            'release = Path(os.environ["HOLDER_RELEASE"])\n'
            'while not gate.exists() and not release.exists():\n'
            '    time.sleep(0.01)\n'
            'if release.exists():\n'
            '    raise SystemExit(0)\n'
            'with (directory / "slot-1.lock").open("a+") as slot:\n'
            '    fcntl.flock(slot, fcntl.LOCK_EX)\n'
            '    ready.touch()\n'
            '    acquired.touch()\n'
            '    while not release.exists():\n'
            '        time.sleep(0.01)\n')
        holder = subprocess.Popen([sys.executable, "-B", str(holder_script)], env=self.env)
        results = []
        output_path = self.tmp / "fold-output"

        def run_fold():
            results.append(self.fold(
                {"tests/test_a.py": script("main", "sys.exit(7)")},
                {"tests/test_a.py": script("feature", """from pathlib import Path
if Path(os.environ["RUN_LOG"]).read_text().split().count("feature") == 2:
    Path(os.environ["HOLDER_GATE"]).touch()
    deadline = time.monotonic() + 10
    while not Path(os.environ["HOLDER_READY"]).exists() and time.monotonic() < deadline:
        time.sleep(0.01)
sys.exit(7)""")},
                timeout=10,
                output_path=output_path,
            ))

        fold_thread = threading.Thread(target=run_fold)
        fold_thread.start()

        def cleanup():
            Path(paths["HOLDER_RELEASE"]).touch()
            try:
                holder.wait(timeout=5)
            except subprocess.TimeoutExpired:
                holder.terminate()
                holder.wait(timeout=5)
            fold_thread.join(timeout=20)

        self.addCleanup(cleanup)
        deadline = time.monotonic() + 20
        while not Path(paths["HOLDER_ACQUIRED"]).exists() and fold_thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(Path(paths["HOLDER_ACQUIRED"]).exists(), "the competing fold did not acquire the slot")
        self.assertEqual(self.runs(), ["feature", "feature"], "main ran while the other fold held the slot")
        waiting = "python-suite: waiting for host check slot(s) 1/1"
        deadline = time.monotonic() + 20
        output = ""
        while fold_thread.is_alive() and time.monotonic() < deadline:
            output = output_path.read_text() if output_path.exists() else ""
            if waiting in output:
                break
            time.sleep(0.01)
        self.assertIn(waiting, output)
        self.assertEqual(self.runs(), ["feature", "feature"], "main ran while the other fold held the slot")
        Path(paths["HOLDER_RELEASE"]).touch()
        fold_thread.join(timeout=20)
        self.assertFalse(fold_thread.is_alive(), "the fold did not resume after the slot was released")
        self.assertEqual(len(results), 1)
        r = results[0]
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
