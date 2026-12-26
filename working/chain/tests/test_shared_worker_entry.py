"""Entry-level regression for checkpointing the live private worker clone."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CONTAINER_IMAGE = os.environ.get("PR_CHAIN_TEST_CONTAINER_IMAGE", "python:3.14-slim")
if (not CONTAINER_IMAGE or CONTAINER_IMAGE.startswith("-")
        or any(char.isspace() for char in CONTAINER_IMAGE) or "\0" in CONTAINER_IMAGE):
    raise ValueError("PR_CHAIN_TEST_CONTAINER_IMAGE must be one Docker image reference")

from chain.shared_authority import ResourceIdentity, ResourceKind
from chain.shared_checkpoint import capture_checkpoint


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def make_repo(path: Path) -> None:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "--quiet", "-b", "main", str(path)], check=True)
    git(path, "config", "user.name", "entry test")
    git(path, "config", "user.email", "entry-test@example.invalid")
    (path / "tracked.txt").write_text("base\n", encoding="utf-8")
    git(path, "add", "tracked.txt")
    git(path, "commit", "--quiet", "-m", "base")


class SharedWorkerEntryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Load the real CLI module without invoking main().  The runner and
        # provider are replaced with a harmless fixture command in each test.
        os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
        loader = importlib.machinery.SourceFileLoader(
            "prchain_shared_worker_entry_test", str(ROOT / "bin" / "pr-chain")
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        cls.pc = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.pc)

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="shared-worker-entry-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / "worktree"
        make_repo(self.workspace)
        self.outdir = self.root / "stage-output"
        self.outdir.mkdir()
        self.brief = self.outdir / "brief.md"
        self.brief.write_text("fixture task\n", encoding="utf-8")
        self.support = self.root / "support" / "chain"
        self.support.mkdir(parents=True)
        (self.support / "ruff_gate.py").write_text("# fixture\n", encoding="utf-8")

    def _patched_cli(self, script: str, timeout: int = 12, *, runner_config=None,
                     credentials=(), executable="/usr/bin/python3"):
        pc = self.pc
        cfg = SimpleNamespace(
            ui_frontend_dir="",
            runner=runner_config or {"type": "local"},
            supervised_controls=False,
            recover_runs=False,
            compute_enabled=False,
            agent_env=[],
            env_allowlist=[],
        )
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(pc, "CFG", cfg))
        stack.enter_context(patch.object(pc, "ROOT", self.root / "support"))
        stack.enter_context(patch.object(pc, "cfg_snapshot", return_value={}))
        stack.enter_context(patch.object(pc, "cfg_damage", return_value=([], [])))
        stack.enter_context(patch.object(pc, "runner", return_value=("fixture", "model")))
        stack.enter_context(patch.object(pc, "kind_for_model", return_value="fixture"))
        stack.enter_context(patch.object(pc, "command_template", return_value="fixture-command"))
        stack.enter_context(patch.object(pc, "agent_cmd", return_value=[executable, "-c", script]))
        stack.enter_context(patch.object(pc, "provider_for_model", return_value=("fixture", None)))
        stack.enter_context(patch.object(pc, "_shared_model_credentials", return_value=tuple(credentials)))
        stack.enter_context(patch.object(pc, "ledger", return_value=None))
        stack.enter_context(patch.object(pc, "log", return_value=None))
        stack.enter_context(patch.object(pc, "agent_tokens", return_value=None))
        stack.enter_context(patch.object(pc, "result_tokens", return_value=None))
        stack.enter_context(patch.object(pc, "AGENT_TIMEOUT", timeout))
        return stack

    def _run(self, script: str, result: list, *, timeout: int = 12) -> threading.Thread:
        pc = self.pc

        def invoke():
            result.append(
                pc._run_shared_agent(
                    "fix", "fixture:model", self.brief, self.workspace, self.outdir,
                    7, None, None, {"GH_TOKEN": "fixture-publisher-secret"}, "fixture prompt",
                )
            )

        thread = threading.Thread(target=invoke, name="shared-worker-entry-test")
        thread.start()
        return thread

    def test_host_runner_keeps_host_environment_and_imports_only_private_results(self) -> None:
        pc = self.pc
        host_home = self.root / "host-home"
        host_home.mkdir()
        output = self.outdir / "fix-report.md"
        script = (
            "import os, pathlib; "
            f"assert os.environ['HOME'] == {str(host_home)!r}; "
            "assert os.environ['PATH'] == '/fixture-tools:/usr/bin'; "
            f"assert pathlib.Path.cwd().parent != pathlib.Path({str(self.workspace.parent)!r}); "
            "pathlib.Path('tracked.txt').write_text('host worker edit'); "
            f"pathlib.Path({str(output)!r}).write_text('host report')"
        )
        with self._patched_cli(script, runner_config={"type": "host"}, executable=sys.executable):
            result = pc._run_shared_agent(
                "fix", "fixture:model", self.brief, self.workspace, self.outdir,
                7, None, None, {"HOME": str(host_home), "PATH": "/fixture-tools:/usr/bin"}, "fixture prompt",
            )
        self.assertEqual(result["rc"], 0, (result, (self.outdir / "err.txt").read_text()))
        self.assertEqual((self.workspace / "tracked.txt").read_text(), "host worker edit")
        self.assertEqual(output.read_text(), "host report")
        self.assertEqual(pc.shared_active_worker(), (None, None))

    @unittest.skipUnless(shutil.which("bwrap") or shutil.which("sandbox-exec"),
                         "host review requires the platform's normal read-only wrapper")
    def test_host_agent_keeps_the_worker_folder_lock(self) -> None:
        """A killed controller leaves its agent running. The agent has to keep the folder it works in (#659)."""
        script = (
            "import os\nfrom pathlib import Path\n"
            "root = next(p for p in Path.cwd().parents if p.name.startswith('pr-chain-worker-'))\n"
            "lock = (root / 'lock').stat()\n"
            "held = []\n"
            "for fd in range(3, 256):\n"
            "    try:\n        info = os.fstat(fd)\n"
            "    except OSError:\n        continue\n"
            "    held.append((info.st_dev, info.st_ino))\n"
            "assert (lock.st_dev, lock.st_ino) in held\n"
        )
        for role in ("fix", "review"):
            with self.subTest(role=role), \
                 self._patched_cli(script, runner_config={"type": "host"}, executable=sys.executable), \
                 patch.object(self.pc, "CHECKOUT", self.workspace), \
                 patch.object(self.pc, "WT_ROOT", self.workspace.parent), \
                 patch.object(self.pc, "wt_for", return_value=self.workspace):
                result = self.pc._run_shared_agent(
                    role, "fixture:model", self.brief, self.workspace, self.outdir,
                    7, None, None, dict(os.environ), "fixture prompt",
                )
                self.assertEqual(result["rc"], 0, (result, (self.outdir / "err.txt").read_text()))

    def test_host_fixer_resolves_a_private_merge_conflict(self) -> None:
        git(self.workspace, "branch", "base")
        (self.workspace / "tracked.txt").write_text("pull request\n")
        git(self.workspace, "commit", "-am", "PR edit")
        pr_head = git(self.workspace, "rev-parse", "HEAD")
        git(self.workspace, "checkout", "base")
        (self.workspace / "tracked.txt").write_text("updated base\n")
        git(self.workspace, "commit", "-am", "base edit")
        merge_head = git(self.workspace, "rev-parse", "HEAD")
        git(self.workspace, "checkout", "main")
        output = self.outdir / "fix-report.md"
        script = (
            "import pathlib, subprocess; "
            f"assert subprocess.check_output(['git', 'rev-parse', 'MERGE_HEAD'], text=True).strip() == {merge_head!r}; "
            "assert '<<<<<<<' in pathlib.Path('tracked.txt').read_text(); "
            "pathlib.Path('tracked.txt').write_text('both edits\\n'); "
            "subprocess.run(['git', 'add', 'tracked.txt'], check=True); "
            "subprocess.run(['git', 'commit', '--no-edit'], check=True); "
            f"pathlib.Path({str(output)!r}).write_text('FIXED')"
        )
        with self._patched_cli(script, runner_config={"type": "host"}, executable=sys.executable):
            result = self.pc._run_shared_agent(
                "fix", "fixture:model", self.brief, self.workspace, self.outdir,
                7, None, None, {"PATH": "/usr/bin"}, "fixture prompt", worker_merge_head=merge_head,
            )
        self.assertEqual(result["rc"], 0, (result, (self.outdir / "err.txt").read_text()))
        self.assertEqual(git(self.workspace, "show", "-s", "--format=%P", "HEAD").split(), [pr_head, merge_head])
        self.assertEqual(git(self.workspace, "status", "--porcelain"), "")
        self.assertEqual((self.workspace / "tracked.txt").read_text(), "both edits\n")
        self.assertEqual(output.read_text(), "FIXED")

    def _run_controller_fix(self, merge_head, script, *, checkpoint=None):
        pc = self.pc
        work = self.root / "controller"
        worktrees = work / "worktrees"
        worktrees.mkdir(parents=True)
        output = work / "prs" / "7" / "r1-fix" / "fix-report.md"
        verdict = work / "verdict.md"
        verdict.write_text("FAIL\n", encoding="utf-8")
        head = git(self.workspace, "rev-parse", "HEAD")
        git(self.workspace, "update-ref", "refs/remotes/origin/main", merge_head)
        publications = []
        script = (
            "from pathlib import Path; import subprocess; "
            f"{script}; Path({str(output)!r}).write_text('FIXED')"
        )

        def record_publication(argv, **_options):
            stage = Path(argv[2])
            publications.append((
                git(stage, "rev-parse", "HEAD"),
                git(stage, "show", "-s", "--format=%P", "HEAD").split(),
                git(stage, "status", "--porcelain"),
            ))
            return subprocess.CompletedProcess(argv, 0, "", "")

        with self._patched_cli(script, runner_config={"type": "host"}, executable=sys.executable) as stack:
            pc.CFG.branch = "main"
            pc.CFG.land_mode = "pr"
            pc.CFG.ui_frontend_dir = None
            pc.CFG.changelog_forbidden = set()
            shared = {"workflow": {"parallel_services": {"checkpoint": checkpoint or {}}}}
            stack.enter_context(patch.multiple(
                pc, WORK=work, WT_ROOT=worktrees, CHECKOUT=self.workspace, SHARED_OWNER=None,
                LIM={**pc.LIM, "daily_token_cap": math.inf}, CODE_INDEX=work / "indexes",
            ))
            for name, value in (
                ("pr_info", {"state": "OPEN", "isCrossRepository": False, "headRefName": "pr"}),
                ("branch_head", head), ("fetch", merge_head), ("issues_text", ""), ("pr_body_guidance", ""),
                ("issue_budget_check", None), ("cap_stop", None), ("install_hook", None), ("stop_procs_in", None),
            ):
                stack.enter_context(patch.object(pc, name, return_value=value))
            stack.enter_context(patch.object(pc, "render", side_effect=lambda _prompt, **data: data["MERGE_STATE"]))
            stack.enter_context(patch.object(pc, "_shared_git_push", side_effect=record_publication))
            stack.enter_context(patch.object(pc.config, "SHARED_CONFIG", shared))
            stack.enter_context(patch.object(pc.config, "profile_for_stage", return_value=None))
            stack.enter_context(patch.object(pc.config, "make_stage_home", return_value=None))
            env = {"PATH": os.defpath, "HOME": os.environ.get("HOME", str(self.root))}
            stack.enter_context(patch.object(pc.config, "stage_env", return_value=env))
            new_head, note = pc.fix(7, 1, "fixture:model", verdict, head, None)

        self.assertEqual(note, "pushed", (output.parent / "err.txt").read_text(encoding="utf-8"))
        self.assertEqual(publications, [(new_head, [head, merge_head], "")])
        return new_head

    def test_controller_fixer_ignores_large_blob_deleted_before_merge(self) -> None:
        (self.workspace / "archive.txt").write_bytes(b"x" * 257)
        git(self.workspace, "add", "archive.txt")
        git(self.workspace, "commit", "-qm", "old archive")
        git(self.workspace, "branch", "base")
        git(self.workspace, "rm", "archive.txt")
        (self.workspace / "tracked.txt").write_text("pull request\n", encoding="utf-8")
        git(self.workspace, "commit", "-qam", "PR edit and archive removal")
        git(self.workspace, "checkout", "base")
        (self.workspace / "tracked.txt").write_text("updated base\n", encoding="utf-8")
        git(self.workspace, "commit", "-qam", "base edit")
        merge_head = git(self.workspace, "rev-parse", "HEAD")
        git(self.workspace, "checkout", "main")
        script = (
            "assert '<<<<<<<' in Path('tracked.txt').read_text(); "
            "Path('tracked.txt').write_text('resolved\\n'); "
            "subprocess.run(['git', 'add', 'tracked.txt'], check=True); "
            "subprocess.run(['git', 'commit', '--no-edit'], check=True)"
        )
        new_head = self._run_controller_fix(merge_head, script, checkpoint={"max_file_bytes": 256})
        self.assertNotIn("archive.txt", git(self.workspace, "ls-tree", "--name-only", new_head).splitlines())

    def _merge_with_large_archive(self, *, archive_in_pr: bool, archive_in_base: bool) -> str:
        git(self.workspace, "branch", "base")
        archive = self.workspace / "archive.txt"
        if archive_in_pr:
            archive.write_bytes(b"x" * 257)
            git(self.workspace, "add", "archive.txt")
        (self.workspace / "tracked.txt").write_text("pull request\n", encoding="utf-8")
        git(self.workspace, "commit", "-qam", "PR edit")
        git(self.workspace, "checkout", "base")
        if archive_in_base:
            archive.write_bytes(b"x" * 257)
            git(self.workspace, "add", "archive.txt")
            git(self.workspace, "commit", "-qm", "add base archive")
            if not archive_in_pr:
                git(self.workspace, "rm", "archive.txt")
        (self.workspace / "tracked.txt").write_text("updated base\n", encoding="utf-8")
        git(self.workspace, "commit", "-qam", "base edit")
        merge_head = git(self.workspace, "rev-parse", "HEAD")
        git(self.workspace, "checkout", "main")
        script = (
            "assert '<<<<<<<' in Path('tracked.txt').read_text(); "
            "Path('tracked.txt').write_text('resolved\\n'); "
            "subprocess.run(['git', 'add', 'tracked.txt'], check=True); "
            "subprocess.run(['git', 'commit', '--no-edit'], check=True)"
        )
        return self._run_controller_fix(merge_head, script, checkpoint={"max_file_bytes": 256})

    def test_controller_fixer_imports_a_merge_after_base_archive_removal(self) -> None:
        new_head = self._merge_with_large_archive(archive_in_pr=False, archive_in_base=True)
        self.assertNotIn("archive.txt", git(self.workspace, "ls-tree", "--name-only", new_head).splitlines())

    def test_controller_fixer_imports_a_merge_with_archive_from_pr_head(self) -> None:
        new_head = self._merge_with_large_archive(archive_in_pr=True, archive_in_base=False)
        self.assertEqual(git(self.workspace, "show", f"{new_head}:archive.txt"), "x" * 257)

    def test_controller_fixer_starts_with_an_identical_archive_in_both_heads(self) -> None:
        new_head = self._merge_with_large_archive(archive_in_pr=True, archive_in_base=True)
        self.assertEqual(git(self.workspace, "show", f"{new_head}:archive.txt"), "x" * 257)

    def test_controller_fixer_recreates_an_autostaged_conflict(self) -> None:
        git(self.workspace, "branch", "base")
        (self.workspace / "tracked.txt").write_text("pull request\n", encoding="utf-8")
        git(self.workspace, "commit", "-qam", "PR edit")
        git(self.workspace, "checkout", "base")
        (self.workspace / "tracked.txt").write_text("updated base\n", encoding="utf-8")
        git(self.workspace, "commit", "-qam", "base edit")
        merge_head = git(self.workspace, "rev-parse", "HEAD")
        git(self.workspace, "checkout", "main")
        git(self.workspace, "config", "rerere.enabled", "true")
        git(self.workspace, "config", "rerere.autoupdate", "true")
        recorded = self.root / "recorded-resolution"
        git(self.workspace, "worktree", "add", "--detach", str(recorded), "HEAD")
        merge_command = ["git", "-C", str(recorded), "merge", "--no-edit", merge_head]
        first = subprocess.run(merge_command, check=False, capture_output=True, text=True)
        self.assertEqual(first.returncode, 1, first.stderr)
        (recorded / "tracked.txt").write_text("recorded resolution\n", encoding="utf-8")
        git(recorded, "rerere")
        git(recorded, "merge", "--abort")
        replay = subprocess.run(merge_command, check=False, capture_output=True, text=True)
        self.assertEqual(replay.returncode, 1, replay.stderr)
        self.assertEqual(git(recorded, "ls-files", "-u"), "")
        self.assertEqual(git(recorded, "rev-parse", "MERGE_HEAD"), merge_head)
        git(recorded, "merge", "--abort")
        script = (
            "assert subprocess.check_output(['git', 'rev-parse', 'MERGE_HEAD'], text=True).strip() "
            f"== {merge_head!r}; "
            "assert '<<<<<<<' in Path('tracked.txt').read_text(); "
            "Path('tracked.txt').write_text('worker resolution\\n'); "
            "subprocess.run(['git', 'add', 'tracked.txt'], check=True); "
            "subprocess.run(['git', 'commit', '--no-edit'], check=True)"
        )
        self._run_controller_fix(merge_head, script)

    def test_controller_fixer_can_commit_a_clean_private_merge(self) -> None:
        git(self.workspace, "branch", "base")
        git(self.workspace, "mv", "tracked.txt", "renamed.txt")
        git(self.workspace, "commit", "-qm", "rename tracked file")
        git(self.workspace, "checkout", "base")
        (self.workspace / "tracked.txt").write_text("updated base\n", encoding="utf-8")
        git(self.workspace, "commit", "-qam", "base edit")
        merge_head = git(self.workspace, "rev-parse", "HEAD")
        git(self.workspace, "checkout", "main")
        git(self.workspace, "config", "merge.renames", "false")
        script = (
            "assert subprocess.check_output(['git', 'ls-files', '-u'], text=True) == ''; "
            "assert Path('renamed.txt').read_text() == 'updated base\\n'; "
            "subprocess.run(['git', 'commit', '--no-edit'], check=True)"
        )
        self._run_controller_fix(merge_head, script)

    @unittest.skipUnless(shutil.which("bwrap") or shutil.which("sandbox-exec"),
                         "host review requires the platform's normal read-only wrapper")
    def test_host_review_can_write_output_but_not_source(self) -> None:
        pc = self.pc
        # macOS often supplies a path beneath /var while the real path starts
        # with /private/var. Exercise the same alias behavior on Linux.
        alias = self.root / "temp-alias"
        alias.symlink_to(self.root, target_is_directory=True)
        stage_output = alias / self.outdir.name
        output = stage_output / "verdict.md"
        script = (
            "from pathlib import Path\n"
            "try:\n    Path('tracked.txt').write_text('forbidden')\n"
            "except OSError:\n    pass\n"
            "else:\n    raise AssertionError('review could write source')\n"
            f"Path({str(output)!r}).write_text('PASS\\n')\n"
        )
        with self._patched_cli(script, runner_config={"type": "host"}, executable=sys.executable), \
             patch.object(pc, "CHECKOUT", self.workspace), patch.object(pc, "WT_ROOT", self.workspace.parent), \
             patch.object(pc, "wt_for", return_value=self.workspace):
            result = pc._run_shared_agent(
                "review", "fixture:model", stage_output / self.brief.name, self.workspace, stage_output,
                7, None, None, dict(os.environ), "fixture prompt",
            )
        self.assertEqual(result["rc"], 0, (result, (self.outdir / "err.txt").read_text()))
        self.assertEqual(output.read_text(), "PASS\n")

    @unittest.skipUnless(shutil.which("bwrap") or shutil.which("sandbox-exec"),
                         "host review requires the platform's normal read-only wrapper")
    def test_host_review_imports_reports_with_probe_scratch_symlinks(self) -> None:
        pc = self.pc
        output = self.outdir / "verdict.md"
        script = (
            "from pathlib import Path\n"
            f"output = Path({str(output)!r})\n"
            "probes = output.parent / 'probes'\n"
            "scratch = probes / 'pytest-root'\n"
            "scratch.mkdir(parents=True)\n"
            "(probes / 'probe.py').write_text('ordinary probe')\n"
            "(scratch / 'test_current').symlink_to(Path.cwd(), target_is_directory=True)\n"
            "output.write_text('PASS\\n')\n"
        )
        with self._patched_cli(script, runner_config={"type": "host"}, executable=sys.executable), \
             patch.object(pc, "CHECKOUT", self.workspace), patch.object(pc, "WT_ROOT", self.workspace.parent), \
             patch.object(pc, "wt_for", return_value=self.workspace):
            result = pc._run_shared_agent(
                "review", "fixture:model", self.brief, self.workspace, self.outdir,
                7, None, None, dict(os.environ), "fixture prompt",
            )
        self.assertEqual(result["rc"], 0, (result, (self.outdir / "err.txt").read_text()))
        self.assertEqual(output.read_text(), "PASS\n")
        self.assertEqual((self.outdir / "probes" / "probe.py").read_text(), "ordinary probe")
        self.assertFalse((self.outdir / "probes" / "pytest-root").exists())

    @unittest.skipUnless(shutil.which("bwrap") or shutil.which("sandbox-exec"),
                         "host review requires the platform's normal read-only wrapper")
    def test_host_review_survives_a_pytest_temp_tree_in_its_output(self) -> None:
        """#541: pytest's pytest-of-<user> tree is dropped; any other top-level symlink still rejects the result."""
        pc = self.pc
        output = self.outdir / "verdict.md"
        for link, accepted in (("pytest-of-worker/pytest-current", True), ("notes/current", False)):
            with self.subTest(link=link):
                output.unlink(missing_ok=True)
                script = (
                    "from pathlib import Path\n"
                    f"output = Path({str(output)!r})\n"
                    f"link = output.parent / {link!r}\n"
                    "link.parent.mkdir()\n"
                    "(link.parent / 'leftover.txt').write_text('temporary')\n"
                    "link.symlink_to(Path.cwd(), target_is_directory=True)\n"
                    "output.write_text('PASS\\n')\n"
                )
                with self._patched_cli(script, runner_config={"type": "host"}, executable=sys.executable), \
                     patch.object(pc, "CHECKOUT", self.workspace), \
                     patch.object(pc, "WT_ROOT", self.workspace.parent), \
                     patch.object(pc, "wt_for", return_value=self.workspace):
                    pc._run_shared_agent(
                        "review", "fixture:model", self.brief, self.workspace, self.outdir,
                        7, None, None, dict(os.environ), "fixture prompt",
                    )
                self.assertEqual(output.exists(), accepted, (self.outdir / "err.txt").read_text())
                self.assertFalse((self.outdir / link).parent.exists())

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("bwrap"),
                         "entry regression requires Linux bubblewrap")
    def test_live_private_clone_is_checkpointed_then_state_restored(self) -> None:
        self._check_live_worker_checkpoint("local")

    def test_host_worker_checkpoint_captures_its_private_checkout(self) -> None:
        self._check_live_worker_checkpoint("host")

    def _check_live_worker_checkpoint(self, runner_type: str) -> None:
        pc = self.pc
        pc._set_shared_active_worker(None, None)
        script = (
            "import pathlib, time\n"
            "pathlib.Path('tracked.txt').write_text('worker edit visible to checkpoint\\n')\n"
            "pathlib.Path('worker-ready').write_text('ready')\n"
            "gate = pathlib.Path('continue')\n"
            "deadline = time.monotonic() + 180\n"
            "while not gate.exists() and time.monotonic() < deadline:\n"
            "    time.sleep(.02)\n"
            "raise SystemExit(0 if gate.exists() else 3)"
        )
        results: list[dict] = []
        with self._patched_cli(script, timeout=None, runner_config={"type": runner_type},
                               executable=sys.executable if runner_type == "host" else "/usr/bin/python3"):
            thread = self._run(script, results)
            active_path = None
            deadline = time.monotonic() + 120  # only a hang takes this long; a busy computer starts the worker late (#837)
            try:
                while time.monotonic() < deadline:
                    active_path, pid = pc.shared_active_worker()
                    if active_path and (active_path / "worker-ready").exists():
                        break
                    if not thread.is_alive():
                        detail = (self.outdir / "err.txt").read_text(errors="replace") if (self.outdir / "err.txt").exists() else ""
                        self.fail(f"worker exited before becoming observable: {results!r}; stderr={detail!r}")
                    time.sleep(0.02)
                else:
                    self.fail("isolated worker did not publish its live checkpoint source")

                self.assertIsInstance(pid, int)
                os.kill(pid, 0)
                self.assertNotEqual(active_path.resolve(), self.workspace.resolve())
                self.assertEqual(git(active_path, "remote", "-v"), "")
                self.assertEqual(git(active_path, "rev-parse", "--show-toplevel"), str(active_path))

                snapshot = capture_checkpoint(
                    active_path,
                    repository="example-org/example-repo",
                    resource=ResourceIdentity("example-org/example-repo", ResourceKind.ISSUE, 7),
                    generation="entry-test-generation",
                    run_id="entry-test-run",
                    stage="FIX",
                    config_version="entry-test-config",
                )
                saved = subprocess.run(
                    ["git", "-C", str(active_path), "show", f"{snapshot.commit_oid}:working/tracked.txt"],
                    check=True, capture_output=True, text=True,
                ).stdout
                self.assertEqual(saved, "worker edit visible to checkpoint\n")
                (active_path / "continue").write_text("go", encoding="utf-8")
            finally:
                if active_path is not None:
                    (active_path / "continue").touch(exist_ok=True)
                thread.join(timeout=120)

        self.assertFalse(thread.is_alive(), "shared worker entry thread did not finish")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["rc"], 0, results[0])
        self.assertEqual((self.workspace / "tracked.txt").read_text(), "worker edit visible to checkpoint\n")
        self.assertEqual(pc.shared_active_worker(), (None, None))
        self.assertIsNone(pc.SHARED_ACTIVE_WORKTREE)
        self.assertIsNone(pc.SHARED_ACTIVE_AGENT_PID)

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("bwrap"),
                         "entry regression requires Linux bubblewrap")
    def test_nonzero_worker_exit_restores_observation_state(self) -> None:
        pc = self.pc
        pc._set_shared_active_worker(None, None)
        results: list[dict] = []
        with self._patched_cli("raise SystemExit(9)"):
            thread = self._run("raise SystemExit(9)", results)
            thread.join(timeout=120)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0]["rc"], 9, results[0])
        self.assertEqual(pc.shared_active_worker(), (None, None))
        self.assertIsNone(pc.SHARED_ACTIVE_WORKTREE)
        self.assertIsNone(pc.SHARED_ACTIVE_AGENT_PID)

    @unittest.skipUnless(sys.platform in ("linux", "darwin") and shutil.which("docker"),
                         "entry regression requires local Docker on macOS or Linux")
    def test_configured_container_runner_uses_private_checkpoint_source(self) -> None:
        from chain.shared_worker import WorkerIsolationError, current_runner_supported

        try:
            current_runner_supported("container", runtime="docker", image=CONTAINER_IMAGE)
        except WorkerIsolationError as exc:
            self.skipTest(str(exc))
        pc = self.pc
        pc._set_shared_active_worker(None, None)
        script = "import pathlib, time\npath = pathlib.Path('/workspace/tracked.txt')\npath.write_text('container entry edit\\n')\npathlib.Path('/workspace/worker-ready').write_text('ready')\ngate = pathlib.Path('/workspace/continue')\ndeadline = time.monotonic() + 180\nwhile not gate.exists() and time.monotonic() < deadline:\n    time.sleep(.02)\ngate.unlink(missing_ok=True)\npathlib.Path('/workspace/worker-ready').unlink(missing_ok=True)\nraise SystemExit(0)"
        runner_config = {
            "type": "container", "runtime": "docker", "image": CONTAINER_IMAGE,
            "size": "default", "tools": [], "network": "none",
        }
        results: list[dict] = []
        with self._patched_cli(
            script, timeout=None, runner_config=runner_config,
            executable="/usr/local/bin/python3",
        ):
            thread = self._run(script, results)
            active_path = None
            deadline = time.monotonic() + 120
            try:
                while time.monotonic() < deadline:
                    active_path, pid = pc.shared_active_worker()
                    if active_path and (active_path / "worker-ready").exists():
                        break
                    if not thread.is_alive():
                        detail = (self.outdir / "err.txt").read_text(errors="replace") if (self.outdir / "err.txt").exists() else ""
                        self.fail(f"container worker exited before checkpoint observation: {results!r}; stderr={detail!r}")
                    time.sleep(0.02)
                else:
                    self.fail("container worker did not publish its private checkpoint source")

                self.assertIsInstance(pid, int)
                os.kill(pid, 0)
                self.assertNotEqual(active_path.resolve(), self.workspace.resolve())
                self.assertEqual(git(active_path, "remote", "-v"), "")
                snapshot = capture_checkpoint(
                    active_path,
                    repository="example-org/example-repo",
                    resource=ResourceIdentity("example-org/example-repo", ResourceKind.ISSUE, 7),
                    generation="container-entry-generation",
                    run_id="container-entry-run",
                    stage="BUILD",
                    config_version="container-entry-config",
                )
                saved = subprocess.run(
                    ["git", "-C", str(active_path), "show", f"{snapshot.commit_oid}:working/tracked.txt"],
                    check=True, capture_output=True, text=True,
                ).stdout
                self.assertEqual(saved, "container entry edit\n")
                (active_path / "continue").write_text("go", encoding="utf-8")
            finally:
                if active_path is not None:
                    (active_path / "continue").touch(exist_ok=True)
                thread.join(timeout=120)

        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0]["rc"], 0, results[0])
        self.assertEqual((self.workspace / "tracked.txt").read_text(), "container entry edit\n")
        self.assertEqual(pc.shared_active_worker(), (None, None))
        self.assertIsNone(pc.SHARED_ACTIVE_WORKTREE)
        self.assertIsNone(pc.SHARED_ACTIVE_AGENT_PID)


if __name__ == "__main__":
    unittest.main()
