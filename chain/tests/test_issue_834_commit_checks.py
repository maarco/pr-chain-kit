"""#834: configured commit checks run before fixer and builder pushes."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
PR = 834


class CommitChecks(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="issue834-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.wt = self.root / "wtroot" / "repo"
        self.wt.mkdir(parents=True)
        os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(self.root / "work"))
        loader = importlib.machinery.SourceFileLoader("pc834", str(ROOT / "bin/pr-chain"))
        pc = self.pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(pc)
        # The cached config keeps the first test's work folder. A round folder is renamed to a name with the second in it.
        shutil.rmtree(pc.WORK / "prs", ignore_errors=True)
        self.origin = self.root / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", str(self.origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.wt)], check=True)
        for key, value in (("user.name", "Test"), ("user.email", "test@example.invalid"), ("commit.gpgsign", "false")):
            self.git("config", key, value)
        self.git("remote", "add", "origin", str(self.origin))
        self.base = self.commit({"app.txt": "base\n"}, "base")
        self.git("push", "-q", "origin", "main")
        self.pc.CHECKOUT = self.wt
        self.pc.WT_ROOT = self.root / "wtroot"
        self.pc.CFG.commit_checks = ()
        self.pc.CFG.fragment_dir = ""
        self.pc.CFG.changelog_forbidden = ()
        self.pc.COMMIT_CHECK_TIMEOUT = 5
        self.pc.wt_for = lambda _directory: self.wt
        self.pc.make_wt = lambda *_args, **_kwargs: None
        self.pc.drop_wt = lambda *_args, **_kwargs: None
        self.pc.ledger = lambda **_row: None
        self.pc.issue_set = lambda *_args, **_kwargs: None
        self.pc.base_remote_ref = lambda: "origin/main"
        self.pc.render = lambda *_args, **_kwargs: "Follow the task and save the report.\n"
        self.verdict_path = self.root / "verdict.md"
        self.verdict_path.write_text("FAIL\n- P1 test: the original finding remains\n")
        self.pc.log = lambda message: self.logs.append(message)
        self.logs = []
        self.check_count = 0
        real_sh = self.pc.sh

        def sh(*args, **options):
            if args[0] == "git" and "push" in args:
                return subprocess.run(args, check=False, capture_output=True, text=True)
            if args[0] == "gh" and args[1:3] == ("pr", "create"):
                return subprocess.CompletedProcess(args, 0, "https://example.invalid/owner/repo/pull/123\n", "")
            return real_sh(*args, **options)

        self.pc.sh = sh

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.wt), *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files, message):
        for name, content in files.items():
            path = self.wt / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            self.git("add", name)
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def command(self, source):
        self.check_count += 1
        path = self.root / f"check-{self.check_count}.py"
        path.write_text(source)
        return shlex.join([sys.executable, "-B", str(path)])

    def prepare_fix(self):
        self.git("checkout", "-qb", "pr")
        self.head = self.commit({"app.txt": "pr\n"}, "pull request")
        self.git("push", "-q", "origin", "pr")
        self.pc.pr_info = lambda _pr: {"state": "OPEN", "isCrossRepository": False, "headRefName": "pr"}
        self.pc.branch_head = lambda _info: self.remote("pr")
        self.pc.fetch = lambda _info: self.base
        self.pc.public_pr_body = lambda _info: ""
        self.pc.issues_text = lambda _info: ""
        self.pc.pr_body_guidance = lambda *_args: ""
        self.pc.ruff_added = lambda *_args: []
        self.pc.attributed_commits = lambda *_args: []

    def remote(self, branch):
        result = subprocess.run(["git", "-C", str(self.wt), "ls-remote", "origin", f"refs/heads/{branch}"],
                                check=True, capture_output=True, text=True)
        return result.stdout.split()[0] if result.stdout.strip() else ""

    def test_commit_checks_default_empty_and_rejects_blank_commands(self):
        self.assertEqual(self.pc.CFG.commit_checks, ())
        cfg = self.pc.config.Cfg()
        options = {"env": {}, "near": self.root, "fallback": self.root, "folder": self.root / "config"}
        cfg.load({"repo": {"commit_checks": ["python3 -B chain/check_test_discovery.py"]}}, **options)
        self.assertEqual(cfg.commit_checks, ("python3 -B chain/check_test_discovery.py",))
        with self.assertRaises(SystemExit):
            cfg.load({"repo": {"commit_checks": [" "]}}, **options)

    def fixer_agent(self, *, ready_on_first=False):
        calls = []

        def run_agent(_role, _model, brief, _cwd, outdir, _pr, **_options):
            calls.append(brief.read_text())
            if len(calls) == 1:
                content = "ready\n" if ready_on_first else "not ready\n"
                self.commit({"app.txt": content}, "fixer work")
            (outdir / "fix-report.md").write_text("Implemented the requested change.\nFIXED\n")
            return {"rc": 0}

        self.pc.run_agent = run_agent
        return calls

    def test_failing_check_reaches_fixer_and_keeps_its_commit_unpushed(self):
        self.prepare_fix()
        command = self.command("from pathlib import Path\nprint('quick check rejected the work')\nraise SystemExit(9)\n")
        marker = self.root / "second-check-ran"
        second = self.command(f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n")
        self.pc.CFG.commit_checks = (second, command)
        calls = self.fixer_agent()

        result = self.pc.fix(PR, 1, "stub", self.verdict_path, self.head, None)

        self.assertEqual(self.remote("pr"), self.head)
        self.assertEqual(len(calls), 2)
        self.assertIn(command, calls[1])
        self.assertIn("quick check rejected the work", calls[1])
        self.assertTrue(marker.exists())
        self.assertEqual(self.git("rev-list", "--count", f"{self.head}..HEAD"), "1")
        self.assertIsNone(result[0])

    def test_passing_check_allows_fixer_push(self):
        self.prepare_fix()
        command = self.command("from pathlib import Path\nassert Path('app.txt').read_text() == 'ready\\n'\n")
        self.pc.CFG.commit_checks = (command,)
        calls = self.fixer_agent(ready_on_first=True)

        result = self.pc.fix(PR, 1, "stub", self.verdict_path, self.head, None)

        self.assertEqual(len(calls), 1)
        self.assertEqual(result[0], self.remote("pr"))
        self.assertNotEqual(self.remote("pr"), self.head)

    def test_empty_check_list_keeps_existing_fixer_push(self):
        self.prepare_fix()
        self.pc.CFG.commit_checks = ()
        calls = self.fixer_agent(ready_on_first=True)

        result = self.pc.fix(PR, 1, "stub", self.verdict_path, self.head, None)

        self.assertEqual(len(calls), 1)
        self.assertEqual(result[0], self.remote("pr"))
        self.assertNotEqual(self.remote("pr"), self.head)

    def test_timed_out_check_is_named_in_log_and_feedback(self):
        self.prepare_fix()
        command = shlex.join([sys.executable, "-B", "-c", "import time; time.sleep(3)"])
        self.pc.CFG.commit_checks = (command,)
        self.pc.COMMIT_CHECK_TIMEOUT = 0.05
        calls = self.fixer_agent(ready_on_first=True)

        result = self.pc.fix(PR, 1, "stub", self.verdict_path, self.head, None)

        self.assertEqual(self.remote("pr"), self.head)
        self.assertEqual(len(calls), 2)
        self.assertIn(command, calls[1])
        self.assertIn("timed out", calls[1])
        self.assertTrue(any(command in line and "timed out" in line for line in self.logs))
        self.assertIsNone(result[0])

    def test_failing_check_reaches_builder_before_it_can_push(self):
        checkout = self.wt
        builder_wt = self.root / "wtroot" / "builder"
        self.pc.CHECKOUT = checkout
        self.pc.wt_for = lambda _directory: builder_wt

        def make_builder_wt(path, main, branch=None):
            command = ["git", "-C", str(checkout), "worktree", "add", "-q"]
            if branch:
                command.extend(["-b", branch])
            else:
                command.append("--detach")
            command.extend([str(path), main])
            subprocess.run(command, check=True, capture_output=True, text=True)

        self.pc.make_wt = make_builder_wt
        self.wt = builder_wt
        command = self.command("from pathlib import Path\nprint('builder check found an uncalled test')\nraise SystemExit(4)\n")
        self.pc.CFG.commit_checks = (command,)
        self.pc.CFG.changelog_forbidden = ()

        def issue_dir(number):
            directory = self.root / "work" / "prs" / str(number)
            directory.mkdir(parents=True, exist_ok=True)
            return directory

        self.pc.issue_dir = issue_dir
        record = SimpleNamespace(owned_branch_ref="refs/heads/issue-834")
        owner = SimpleNamespace(kind="issue", number=PR, supervisor=None, snapshot=SimpleNamespace(record=record))
        self.pc.current_shared_owner = lambda: owner
        self.pc.gh_json = lambda *args, **_kwargs: [] if args[:2] == ("pr", "list") else {
            "state": "OPEN", "title": "Quick checks", "body": "", "updatedAt": "now"}
        failures = []
        self.pc.issue_end = lambda _n, status, *args, **_kwargs: (failures.append((status, args)), status)[1]
        self.pc.issue_set = lambda *_args, **_kwargs: None
        self.pc.issue_fingerprint = lambda _info: "fingerprint"
        self.pc.shared_existing_issue_pr = lambda _n: None
        self.pc.preflight_issue = lambda *_args, **_kwargs: "build"
        self.pc.ruff_added = lambda *_args: []
        self.pc.attributed_commits = lambda *_args: []
        calls = []

        def run_agent(_role, _model, brief, _cwd, outdir, _pr, **_options):
            calls.append(brief.read_text())
            if len(calls) == 1:
                self.commit({"app.txt": "not ready\n", "tests/test_quick.py": "assert True\n"}, "builder work")
            (outdir / "build-report.md").write_text("Built the change.\nBUILT\n")
            return {"rc": 0}

        self.pc.run_agent = run_agent
        args = SimpleNamespace(build_model="stub")

        result = self.pc.build_issue(PR, args)

        self.assertEqual(self.remote("issue-834"), "")
        self.assertEqual(len(calls), 2, (result, failures))
        self.assertIn(command, calls[1])
        self.assertIn("builder check found an uncalled test", calls[1])
        self.assertEqual(self.git("rev-list", "--count", f"{self.base}..HEAD"), "1")
        self.assertEqual(result, "BUILD-FAILED")


if __name__ == "__main__":
    raise SystemExit(unittest.main())
