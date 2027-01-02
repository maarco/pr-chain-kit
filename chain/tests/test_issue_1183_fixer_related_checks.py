"""Fixer-related commands block newly red checks and report unavailable checks."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="fix-related-1183-"))
shutil.rmtree(TMP)
TMP.mkdir()
os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(TMP / "work"))
loader = importlib.machinery.SourceFileLoader("chain_issue_1183", str(ROOT / "bin/pr-chain"))
chain = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(chain)


class FixerRelatedChecks(unittest.TestCase):
    def make_scenario(self, edits, *, initial="old", check_command=None, timeout=5):
        root = pathlib.Path(tempfile.mkdtemp(prefix="case-1183-", dir=TMP))
        repo = root / "repo"
        remote = root / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", "--initial-branch=main", str(remote)], check=True)
        subprocess.run(["git", "init", "-q", "--initial-branch=main", str(repo)], check=True)

        def git(*args):
            return subprocess.run(
                ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
                check=True, capture_output=True, text=True,
            ).stdout.strip()

        (repo / "README.md").write_text("base\n")
        git("add", "README.md")
        git("commit", "-qm", "base")
        base = git("rev-parse", "HEAD")
        git("remote", "add", "origin", str(remote))
        git("push", "-q", "origin", "main")
        git("checkout", "-qb", "pr")
        (repo / "src").mkdir()
        source = repo / "src" / "voice.py"
        source.write_text(f'value = {initial!r}\n')
        git("add", "src/voice.py")
        git("commit", "-qm", "PR source")
        git("push", "-q", "origin", "pr")
        head = git("rev-parse", "HEAD")
        checker = root / "check_related.py"
        checker.write_text(
            "import pathlib, sys\n"
            "source = pathlib.Path(sys.argv[-1]).read_text()\n"
            "if 'broken' in source:\n"
            "    print('FAIL tests/test_voice_legacy.py::test_uses_old_label')\n"
            "    raise SystemExit(1)\n"
            "print('related tests passed')\n"
        )
        command = check_command or [sys.executable, "-B", str(checker), "{files}"]
        events = []
        pushes = []
        briefs = []
        original_sh = chain.sh

        def tracked_sh(*args, **kwargs):
            if args and args[0] == "git" and "push" in args:
                pushes.append(args)
                return subprocess.CompletedProcess(args, 0, "", "")
            return original_sh(*args, **kwargs)

        def run_agent(_role, _model, brief, _cwd, outdir, _pr, **_kwargs):
            index = len(briefs)
            briefs.append(pathlib.Path(brief).read_text())
            if index >= len(edits):
                return {"rc": 0}
            source.write_text(f"value = {edits[index]!r}\n")
            git("add", "src/voice.py")
            git("commit", "-qm", f"fix attempt {index + 1}")
            (pathlib.Path(outdir) / "fix-report.md").write_text("## Checks run\nlocal\n\nFIXED\n")
            return {"rc": 0}

        with patch.object(chain, "sh", side_effect=tracked_sh), \
                patch.object(chain, "WORK", root / "work"), \
                patch.object(chain, "pr_info", return_value={"state": "OPEN", "isCrossRepository": False,
                                                               "headRefName": "pr"}), \
                patch.object(chain, "branch_head", return_value=head), \
                patch.object(chain, "fetch", return_value=base), \
                patch.object(chain, "contains_main", return_value=True), \
                patch.object(chain, "base_remote_ref", return_value="origin/main"), \
                patch.object(chain, "wt_for", return_value=repo), \
                patch.object(chain, "make_wt"), patch.object(chain, "drop_wt"), \
                patch.object(chain, "public_pr_body", return_value=""), \
                patch.object(chain, "issues_text", return_value=""), \
                patch.object(chain, "pr_body_guidance", return_value=""), \
                patch.object(chain, "render", return_value="fix brief"), \
                patch.object(chain, "brief_findings", return_value="finding"), \
                patch.object(chain, "run_agent", side_effect=run_agent), \
                patch.object(chain, "ruff_added", return_value=[]), \
                patch.object(chain, "ledger", side_effect=lambda **event: events.append(event)), \
                patch.object(chain.CFG, "fix_checks", [{"name": "voice-related", "match": ["src/voice.py"],
                                                          "cmd": command, "timeout": timeout}], create=True):
            result = chain.fix(1183, 1, "stub", root / "verdict.md", head, None)

        return result, pushes, briefs, events

    def test_newly_red_check_is_sent_back_once_and_then_pushes_green_fix(self):
        result, pushes, briefs, _events = self.make_scenario(["broken first attempt", "corrected"])
        self.assertEqual(len(briefs), 2, f"fixer did not receive related-test failure; agent runs: {len(briefs)}")
        self.assertIn("tests/test_voice_legacy.py::test_uses_old_label", briefs[1])
        self.assertEqual(len(pushes), 1, f"passing retry should push once: {result}")
        self.assertEqual(result[1], "pushed")

    def test_second_newly_red_check_ends_round_without_push(self):
        result, pushes, briefs, _events = self.make_scenario(["broken first attempt", "broken again"])
        self.assertEqual(len(briefs), 2, f"fixer did not receive related-test failure: {len(briefs)}")
        self.assertFalse(pushes, f"red related tests were pushed: {result}")
        self.assertIn("fixer's tests are red", result[1])
        self.assertIn("tests/test_voice_legacy.py::test_uses_old_label", result[1])

    def test_a_check_already_red_on_the_pr_head_does_not_block_push(self):
        result, pushes, briefs, _events = self.make_scenario(["broken after fix"], initial="broken before fix")
        self.assertEqual(len(briefs), 1, f"base-red check should not retry the fixer: {len(briefs)}")
        self.assertEqual(len(pushes), 1, f"a pre-existing red check should not block the push: {result}")

    def test_opaque_baseline_failure_does_not_hide_candidate_red(self):
        check = {"name": "suite", "match": ["src/**"], "cmd": ["suite"], "timeout": 5}
        events = []
        with patch.object(chain.CFG, "fix_checks", [check], create=True), \
                patch.object(chain, "run_fix_check", side_effect=[("failed", "1 failed after 1.2s"),
                                                                    ("failed", "1 failed after 1.3s")]), \
                patch.object(chain, "sh", return_value=subprocess.CompletedProcess([], 0, "", "")), \
                patch.object(chain, "ledger", side_effect=lambda **event: events.append(event)):
            failures = chain.fixer_check_failures(1183, 1, pathlib.Path("/tmp"), "base", "candidate",
                                                  ["src/a.py"])
        self.assertEqual(len(failures), 1, f"opaque candidate failure was assumed to match baseline: {failures}")
        self.assertIn("1 failed after 1.2s", failures[0])
        self.assertTrue(any(event.get("result") == "red" for event in events), events)

    def test_identical_opaque_baseline_failure_does_not_block(self):
        check = {"name": "suite", "match": ["src/**"], "cmd": ["suite"], "timeout": 5}
        events = []
        with patch.object(chain.CFG, "fix_checks", [check], create=True), \
                patch.object(chain, "run_fix_check", side_effect=[("failed", "1 failed"),
                                                                    ("failed", "1 failed")]), \
                patch.object(chain, "sh", return_value=subprocess.CompletedProcess([], 0, "", "")), \
                patch.object(chain, "ledger", side_effect=lambda **event: events.append(event)):
            failures = chain.fixer_check_failures(1183, 1, pathlib.Path("/tmp"), "base", "candidate",
                                                  ["src/a.py"])
        self.assertEqual(failures, [], f"identical opaque baseline failure blocked the fixer: {failures}")
        self.assertTrue(any(event.get("result") == "red-on-base" for event in events), events)

    def test_opaque_new_failure_is_sent_back_and_not_pushed(self):
        script = (
            "import pathlib,sys\n"
            "source=pathlib.Path(sys.argv[-1]).read_text()\n"
            "if 'old' in source: print('1 failed on base')\n"
            "elif 'broken' in source: print('1 failed after fix')\n"
            "else: raise SystemExit(0)\n"
            "raise SystemExit(1)\n"
        )
        command = [sys.executable, "-B", "-c", script, "{files}"]
        result, pushes, briefs, _events = self.make_scenario(
            ["broken first", "broken again"], initial="old", check_command=command
        )
        self.assertEqual(len(briefs), 2, f"opaque related failure was not sent back to fixer: {result}")
        self.assertFalse(pushes, f"opaque new related test failure was pushed: {result}")

    def test_new_failure_is_sent_back_when_a_different_test_was_already_red(self):
        command = [
            sys.executable,
            "-B",
            "-c",
            (
                "import pathlib, sys\n"
                "print('FAIL tests/test_existing.py::test_old_failure')\n"
                "if 'broken' in pathlib.Path(sys.argv[-1]).read_text():\n"
                "    print('FAIL tests/test_new.py::test_regression')\n"
                "raise SystemExit(1)\n"
            ),
            "{files}",
        ]
        result, pushes, briefs, _events = self.make_scenario(["broken"], check_command=command)
        self.assertEqual(len(briefs), 2, f"new test failure was hidden by baseline red: {result}")
        self.assertIn("tests/test_new.py::test_regression", briefs[1])
        self.assertFalse(pushes, f"newly red related test was pushed: {result}")

    def test_additional_unidentified_failure_is_not_hidden_by_a_baseline_test_id(self):
        command = [
            sys.executable,
            "-B",
            "-c",
            (
                "import pathlib, sys\n"
                "print('FAIL tests/test_existing.py::test_old_failure')\n"
                "if 'broken' in pathlib.Path(sys.argv[-1]).read_text():\n"
                "    print('ERROR: additional related test failed without a stable test ID')\n"
                "raise SystemExit(1)\n"
            ),
            "{files}",
        ]
        result, pushes, briefs, _events = self.make_scenario(
            ["broken first", "broken again"], check_command=command
        )
        self.assertEqual(len(briefs), 2, f"unidentified new failure was not sent back to fixer: {result}")
        self.assertIn("additional related test failed", briefs[1])
        self.assertFalse(pushes, f"unidentified related test failure was pushed: {result}")

    def test_failure_count_detects_an_unidentified_failure_over_a_red_baseline(self):
        command = [
            sys.executable,
            "-B",
            "-c",
            (
                "import pathlib, sys\n"
                "print('FAIL tests/test_existing.py::test_old_failure')\n"
                "source = pathlib.Path(sys.argv[-1]).read_text()\n"
                "print('2 failed' if 'broken' in source else '1 failed')\n"
                "raise SystemExit(1)\n"
            ),
            "{files}",
        ]
        result, pushes, briefs, _events = self.make_scenario(
            ["broken first", "broken again"], check_command=command
        )
        self.assertEqual(len(briefs), 2, f"failure count increase was not sent back to fixer: {result}")
        self.assertIn("2 failed", briefs[1])
        self.assertFalse(pushes, f"unidentified related test failure was pushed: {result}")

    def test_failing_test_id_is_kept_when_runner_output_is_long(self):
        command = [
            sys.executable,
            "-B",
            "-c",
            (
                "import pathlib, sys\n"
                "if 'broken' in pathlib.Path(sys.argv[-1]).read_text():\n"
                "    print('FAIL tests/test_voice_legacy.py::test_uses_old_label')\n"
                "    print('runner detail\\n' * 200)\n"
                "    raise SystemExit(1)\n"
                "print('related tests passed')\n"
            ),
            "{files}",
        ]
        result, pushes, briefs, _events = self.make_scenario(
            ["broken first attempt", "corrected"], check_command=command
        )
        self.assertEqual(len(briefs), 2, f"fixer did not receive related-test failure: {result}")
        self.assertIn("tests/test_voice_legacy.py::test_uses_old_label", briefs[1])
        self.assertEqual(len(pushes), 1, f"passing retry should push once: {result}")

    def test_passing_related_check_pushes(self):
        result, pushes, briefs, _events = self.make_scenario(["corrected"])
        self.assertEqual(len(briefs), 1)
        self.assertEqual(len(pushes), 1, f"passing related check should push: {result}")

    def test_file_arguments_are_relative_to_the_configured_check_cwd(self):
        worktree = pathlib.Path(tempfile.mkdtemp(prefix="cwd-1183-", dir=TMP))
        target = worktree / "src" / "features" / "élève.py"
        target.parent.mkdir(parents=True)
        target.write_text("value = 1\n")
        (worktree / "src" / "checker").mkdir()
        command = [
            sys.executable,
            "-B",
            "-c",
            (
                "import pathlib, sys\n"
                "path = sys.argv[-1]\n"
                "exists = pathlib.Path(path).is_file()\n"
                "print(f'checked {path}' if exists else f'missing from cwd: {path}')\n"
                "raise SystemExit(0 if exists else 1)\n"
            ),
            "{files}",
        ]
        check = {"name": "related", "match": ["src/features/**"], "cmd": command,
                 "cwd": "src/checker", "timeout": 5}
        result = chain.run_fix_check(check, ["src/features/élève.py"], worktree)
        self.assertEqual(result[0], "passed", f"file argument was not relative to check cwd: {result}")

    def test_timed_out_related_check_pushes_and_is_recorded(self):
        result, pushes, _briefs, events = self.make_scenario(["corrected"], check_command=["sleep", "5"],
                                                            timeout=0.05)
        self.assertEqual(len(pushes), 1, f"timed out check should not block the push: {result}")
        self.assertTrue(any(event.get("stage") == "fix-check" and event.get("result") == "timeout"
                            for event in events), events)

    def test_unstartable_related_check_pushes_and_is_recorded(self):
        result, pushes, _briefs, events = self.make_scenario(
            ["corrected"], check_command=["pr-chain-missing-check-command"],
        )
        self.assertEqual(len(pushes), 1, f"unstartable check should not block the push: {result}")
        self.assertTrue(any(event.get("stage") == "fix-check" and event.get("result") == "unavailable"
                            for event in events), events)

    def test_permission_denied_check_startup_is_unavailable(self):
        worktree = pathlib.Path(tempfile.mkdtemp(prefix="permission-1183-", dir=TMP))
        target = worktree / "src" / "voice.py"
        target.parent.mkdir()
        target.write_text("value = 1\n")
        command_directory = worktree / "not-an-executable"
        command_directory.mkdir()
        check = {"name": "related", "match": ["src/**"], "cmd": [str(command_directory)],
                 "cwd": ".", "timeout": 5}
        result = chain.run_fix_check(check, ["src/voice.py"], worktree)
        self.assertEqual(result[0], "unavailable", f"permission-denied startup was not ledgerable: {result}")

    def test_started_related_check_exiting_127_is_red_and_retried(self):
        result, pushes, briefs, _events = self.make_scenario(
            ["broken first attempt", "corrected"],
            check_command=[
                "sh",
                "-c",
                (
                    "if grep -q \"value = 'old'\" \"$1\"; then exit 0; fi; "
                    "echo failing-test; exit 127"
                ),
                "x",
                "{files}",
            ],
        )
        self.assertEqual(len(briefs), 2, f"started check failure did not reach the fixer: {briefs}")
        self.assertIn("failing-test", briefs[1])
        self.assertFalse(pushes, f"still-red related check was pushed: {result}")
        self.assertIn("fixer's tests are red", result[1])

    def test_deleted_matched_file_runs_suite_wide_check(self):
        worktree = pathlib.Path(tempfile.mkdtemp(prefix="deleted-1183-", dir=TMP))
        check = {"name": "suite", "match": ["src/**"], "cmd": ["check-suite"], "timeout": 5}
        with patch.object(chain.CFG, "fix_checks", [check], create=True), \
                patch.object(chain, "run_fix_check", side_effect=[("failed", "FAIL legacy-import-test"),
                                                                    ("passed", "suite passed")]) as run, \
                patch.object(chain, "sh", return_value=subprocess.CompletedProcess([], 0, "", "")), \
                patch.object(chain, "ledger"):
            failures = chain.fixer_check_failures(1183, 1, worktree, "base", "candidate", ["src/removed.py"])
        self.assertEqual(run.call_count, 2, f"deleted matched file skipped the suite check: {failures}")
        self.assertEqual(failures, ["suite: FAIL legacy-import-test"])

    def test_deleted_matched_file_is_omitted_from_file_scoped_check(self):
        worktree = pathlib.Path(tempfile.mkdtemp(prefix="deleted-file-1183-", dir=TMP))
        (worktree / "src").mkdir()
        (worktree / "src" / "kept.py").write_text("source\n")
        check = {"name": "related", "match": ["src/**"], "cmd": ["check-related", "{files}"], "timeout": 5}
        with patch.object(chain.CFG, "fix_checks", [check], create=True), \
                patch.object(chain, "run_fix_check", return_value=("passed", "ok")) as run, \
                patch.object(chain, "ledger"):
            failures = chain.fixer_check_failures(
                1183, 1, worktree, "base", "candidate", ["src/removed.py", "src/kept.py"]
            )
        self.assertEqual(failures, [])
        self.assertEqual(run.call_args.args[1], ["src/kept.py"])


if __name__ == "__main__":
    raise SystemExit(unittest.main())
