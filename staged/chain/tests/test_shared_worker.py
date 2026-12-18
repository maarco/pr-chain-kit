"""Real bubblewrap worker isolation using disposable files and fake credentials."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chain.shared_worker import (
    WorkerIsolationError,
    _bwrap_system_root_args,
    current_runner_supported,
    isolated_command,
)


def _git(path: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True,
                            text=True, env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1",
                                            "GIT_CONFIG_GLOBAL": os.devnull})
    return result.stdout.strip()


@unittest.skipUnless(sys.platform == "linux" and shutil.which("bwrap"),
                     "real worker isolation test requires Linux bubblewrap")
class SharedWorkerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="shared-worker-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / "worktree"
        self.workspace.mkdir()
        subprocess.run(["git", "init", "--quiet", "-b", "main", str(self.workspace)], check=True)
        _git(self.workspace, "config", "user.name", "Worker test")
        _git(self.workspace, "config", "user.email", "worker-test@example.invalid")
        (self.workspace / "README.md").write_text("base\n", encoding="utf-8")
        _git(self.workspace, "add", "README.md")
        _git(self.workspace, "commit", "--quiet", "-m", "base")
        # This URL contains only a disposable fixture string. The worker clone
        # must not inherit the host's origin or its credential-shaped value.
        _git(self.workspace, "remote", "add", "origin", "https://fixture:fixture-publisher-credential@example.invalid/repo.git")
        self.output = self.root / "stage-output"
        self.output.mkdir()
        (self.output / "brief.md").write_text("private prompt\n", encoding="utf-8")
        (self.output / "out.jsonl").write_text("controller log\n", encoding="utf-8")
        (self.output / "control-handoff.md").write_text("controller metadata\n", encoding="utf-8")
        self.evidence = self.root / "sealed-evidence"
        self.evidence.mkdir()
        (self.evidence / "sealed.png").write_bytes(b"fixture screenshot bytes")
        self.fake_home = self.root / "fake-home"
        gh = self.fake_home / ".config" / "gh"
        gh.mkdir(parents=True)
        (gh / "hosts.yml").write_text("oauth_token: fixture-publisher-credential\n", encoding="utf-8")

    def test_bwrap_mounts_multiarch_lib_and_lib64_paths(self) -> None:
        distro = self.root / "ubuntu-layout"
        usr = distro / "usr"
        (usr / "bin").mkdir(parents=True)
        (usr / "lib" / "x86_64-linux-gnu").mkdir(parents=True)
        (usr / "lib64").mkdir()
        loader = usr / "lib" / "x86_64-linux-gnu" / "ld-linux-x86-64.so.2"
        loader.write_text("fixture loader", encoding="ascii")
        (usr / "lib64" / "ld-linux-x86-64.so.2").symlink_to(
            "../lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"
        )
        (distro / "lib").symlink_to("usr/lib")
        (distro / "lib64").symlink_to("usr/lib64")

        args = _bwrap_system_root_args(distro)

        self.assertEqual(
            args,
            [
                "--ro-bind", str(distro / "usr"), "/usr",
                "--symlink", "usr/bin", "/bin",
                "--ro-bind-try", str(distro / "lib"), "/lib",
                "--ro-bind-try", str(distro / "lib64"), "/lib64",
            ],
        )
        self.assertEqual(
            (distro / "lib64" / "ld-linux-x86-64.so.2").read_text(encoding="ascii"),
            "fixture loader",
        )

    def run_worker(self, code: str, *, model_credentials=(), read_only_workspace=False,
                   allow_untracked=(), exclusions=()):
        sandbox = isolated_command(
            ["/usr/bin/python3", "-c", code], self.workspace,
            {"HOME": str(self.fake_home), "GH_TOKEN": "fixture-publisher-credential",
             "GITHUB_TOKEN": "fixture-publisher-credential", "OPENAI_API_KEY": "fixture-model-api-key",
             "CODEX_ACCESS_TOKEN": "fixture-codex-subscription-credential",
             "SSH_AUTH_SOCK": "/tmp/nonexistent-fixture-socket", "PATH": "/host/credential/bin"},
            writable_paths=(self.output,), read_only_paths=(self.evidence,),
            cwd=self.workspace, workspace_writable=not read_only_workspace,
            model_credentials=model_credentials,
            allow_untracked=allow_untracked,
            exclusions=exclusions,
        )
        return sandbox

    def test_real_namespace_hides_host_credentials_and_controller_metadata(self) -> None:
        code = (
            "import json, os, pathlib; "
            "print(json.dumps({'home':os.environ.get('HOME'), 'gh':os.environ.get('GH_TOKEN'), "
            "'github':os.environ.get('GITHUB_TOKEN'), 'api':os.environ.get('OPENAI_API_KEY'), "
            "'codex':os.environ.get('CODEX_ACCESS_TOKEN'), "
            f"'host_gh':pathlib.Path({str(self.fake_home / '.config/gh/hosts.yml')!r}).exists(), "
            "'controller_log':pathlib.Path('/writable/0/out.jsonl').exists(), "
            "'control':pathlib.Path('/writable/0/control-handoff.md').exists(), "
            "'workspace':pathlib.Path('/workspace/README.md').read_text(), "
            "'evidence':pathlib.Path('/readonly/0/sealed.png').read_bytes().decode()}))"
        )
        sandbox = self.run_worker(code)
        try:
            proc = subprocess.run(sandbox.argv, cwd=sandbox.cwd, env=sandbox.env,
                                  capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["home"], "/home/worker")
            self.assertIsNone(data["gh"])
            self.assertIsNone(data["github"])
            self.assertIsNone(data["api"])
            self.assertIsNone(data["codex"])
            self.assertFalse(data["host_gh"])
            self.assertFalse(data["controller_log"])
            self.assertFalse(data["control"])
            self.assertEqual(data["workspace"], "base\n")
            self.assertEqual(data["evidence"], "fixture screenshot bytes")
            self.assertNotIn("fixture-publisher-credential", str(sandbox.env))
            self.assertEqual(_git(sandbox.workspace_root, "remote", "-v"), "")
        finally:
            sandbox.close()

    def test_explicit_model_key_is_separate_and_publisher_tokens_stay_hidden(self) -> None:
        sandbox = self.run_worker(
            "import os; print(os.getenv('OPENAI_API_KEY')); "
            "print(os.getenv('CODEX_ACCESS_TOKEN')); print(os.getenv('GH_TOKEN'))",
            model_credentials=("OPENAI_API_KEY", "CODEX_ACCESS_TOKEN"),
        )
        try:
            proc = subprocess.run(sandbox.argv, cwd=sandbox.cwd, env=sandbox.env,
                                  capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.splitlines(),
                             ["fixture-model-api-key", "fixture-codex-subscription-credential", "None"])
            self.assertNotIn("fixture-model-api-key", " ".join(sandbox.argv))
            self.assertNotIn("fixture-codex-subscription-credential", " ".join(sandbox.argv))
        finally:
            sandbox.close()

    def test_worker_import_preserves_staged_worktree_and_allowlisted_untracked_state(self) -> None:
        _git(self.workspace, "add", "README.md")
        (self.workspace / "README.md").write_text("staged content\n", encoding="utf-8")
        _git(self.workspace, "add", "README.md")
        (self.workspace / "README.md").write_text("unstaged content\n", encoding="utf-8")
        recovered = self.workspace / "src" / "recovered.py"
        recovered.parent.mkdir()
        recovered.write_text("recovered source\n", encoding="utf-8")
        (self.workspace / ".env").write_text("fixture-publisher-credential\n", encoding="utf-8")
        (self.workspace / "operator-notes.txt").write_text("host only\n", encoding="utf-8")
        source_index = self.workspace / ".git" / "index"
        original_index = source_index.read_bytes()
        source_head = _git(self.workspace, "rev-parse", "HEAD")
        code = (
            "import pathlib, subprocess; root=pathlib.Path('/workspace'); "
            "assert (root/'README.md').read_text() == 'unstaged content\\n'; "
            "assert subprocess.check_output(['git','-C','/workspace','show',':README.md'],text=True) == 'staged content\\n'; "
            "assert (root/'src/recovered.py').read_text() == 'recovered source\\n'; "
            "assert not (root/'.env').exists() and not (root/'operator-notes.txt').exists(); "
            "(root/'new-file.py').write_text('committed source\\n'); "
            "(root/'src/recovered.py').write_text('recovered source committed\\n'); "
            "subprocess.run(['git','-C','/workspace','add','new-file.py','src/recovered.py'],check=True); "
            "subprocess.run(['git','-C','/workspace','commit','-m','worker change'],check=True); "
            "(root/'src/worker-untracked.py').write_text('allowed output\\n'); "
            "(root/'worker-private-output.txt').write_text('must not sync\\n'); "
            "pathlib.Path('/writable/0/decision.json').write_text('{\\\"ok\\\":true}')"
        )
        sandbox = self.run_worker(code, allow_untracked=("src",))
        try:
            self.assertEqual(source_index.read_bytes(), original_index)
            proc = subprocess.run(sandbox.argv, cwd=sandbox.cwd, env=sandbox.env,
                                  capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(_git(sandbox.workspace_root, "remote", "-v"), "")
            worker_head = sandbox.sync_git_workspace()
            self.assertNotEqual(worker_head, source_head)
            self.assertEqual(_git(self.workspace, "rev-parse", "HEAD"), worker_head)
            self.assertEqual(_git(self.workspace, "show", ":README.md"), "staged content")
            self.assertEqual((self.workspace / "README.md").read_text(), "unstaged content\n")
            self.assertEqual((self.workspace / "new-file.py").read_text(), "committed source\n")
            self.assertEqual((self.workspace / "src" / "recovered.py").read_text(), "recovered source committed\n")
            self.assertEqual((self.workspace / "src" / "worker-untracked.py").read_text(), "allowed output\n")
            self.assertFalse((self.workspace / "worker-private-output.txt").exists())
            self.assertEqual((self.workspace / ".env").read_text(), "fixture-publisher-credential\n")
            self.assertEqual((self.workspace / "operator-notes.txt").read_text(), "host only\n")
            sandbox.sync_back(writable_paths={self.output: ("decision.json",)})
            self.assertEqual(json.loads((self.output / "decision.json").read_text()), {"ok": True})
            self.assertEqual((self.output / "out.jsonl").read_text(), "controller log\n")
        finally:
            sandbox.close()

    def test_deleted_recovered_untracked_file_is_removed_without_touching_host_files(self) -> None:
        recovered = self.workspace / "src" / "recovered.py"
        recovered.parent.mkdir()
        recovered.write_text("recovered source\n", encoding="utf-8")
        unrelated = self.workspace / "operator-notes.txt"
        unrelated.write_text("host only\n", encoding="utf-8")
        code = "import pathlib; pathlib.Path('/workspace/src/recovered.py').unlink()"
        sandbox = self.run_worker(code, allow_untracked=("src/recovered.py",))
        try:
            proc = subprocess.run(sandbox.argv, cwd=sandbox.cwd, env=sandbox.env,
                                  capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            sandbox.sync_git_workspace()
            self.assertFalse(recovered.exists())
            self.assertEqual(unrelated.read_text(), "host only\n")
        finally:
            sandbox.close()

    def test_readonly_workspace_and_sync_back_allowlist_are_enforced(self) -> None:
        code = "import pathlib; pathlib.Path('/workspace/README.md').write_text('blocked')"
        sandbox = self.run_worker(code, read_only_workspace=True)
        try:
            proc = subprocess.run(sandbox.argv, cwd=sandbox.cwd, env=sandbox.env,
                                  capture_output=True, text=True, check=False)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual((self.workspace / "README.md").read_text(), "base\n")
            self.assertEqual((self.output / "control-handoff.md").read_text(), "controller metadata\n")
        finally:
            sandbox.close()

    def test_unsupported_runner_fails_closed_with_reason(self) -> None:
        with self.assertRaisesRegex(WorkerIsolationError, "does not support runner type 'ssh'"):
            current_runner_supported("ssh")


if __name__ == "__main__":
    unittest.main()
