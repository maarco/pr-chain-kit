"""#524: a shared-state git call that gets no answer from origin times out instead of hanging the worker."""

from __future__ import annotations

import ast
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import suppress
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chain import shared_authority
from chain.shared_authority import GitPushRefStore, RefStoreError


def _wait_for_child(proc: subprocess.Popen[str], pidfile: Path) -> None:
    """Wait for the fake git child marker; fail if it is still missing after 120 seconds."""
    deadline = time.monotonic() + 120
    while proc.poll() is None and time.monotonic() < deadline and not (pidfile.exists() and pidfile.read_text()):
        time.sleep(0.01)
    if not (pidfile.exists() and pidfile.read_text()):
        raise AssertionError("fake git's child did not write child.pid within 120 seconds")


def _assert_timeout_returns_promptly(test_case: unittest.TestCase, started: float) -> None:
    test_case.assertLess(time.monotonic() - started, 10)


class GitHangTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        subprocess.run(["git", "init", "--quiet", str(root / "repo")], check=True)
        self.store = GitPushRefStore(root / "repo")
        self.pidfile = root / "child.pid"
        # A fake git that hangs like a dead connection. `exec` makes sleep the process the timeout kills.
        fake_bin = root / "bin"
        fake_bin.mkdir()
        fake_git = fake_bin / "git"
        fake_git.write_text(f"#!/bin/sh\necho $$ > {self.pidfile}\nexec sleep 600\n", encoding="utf-8")
        fake_git.chmod(0o755)
        for patch in (
            mock.patch.object(shared_authority, "GIT_TIMEOUT_SECONDS", 1),
            mock.patch.dict(os.environ, {"PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}"}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_checked_call_raises_refstore_error_when_git_hangs(self) -> None:
        started = []
        communicate = subprocess.Popen.communicate

        def after_fake_git_runs(proc: subprocess.Popen[str], *args: object, **kwargs: object) -> object:
            _wait_for_child(proc, self.pidfile)
            started.append(time.monotonic())
            return communicate(proc, *args, **kwargs)

        with self.assertRaisesRegex(RefStoreError, "timed out after 1s"):
            with mock.patch.object(subprocess.Popen, "communicate", after_fake_git_runs):
                self.store._git("ls-remote", "--refs", "origin", "refs/heads/main")
        _assert_timeout_returns_promptly(self, started[0])

    def test_unchecked_call_returns_nonzero_when_git_hangs(self) -> None:
        started = []
        communicate = subprocess.Popen.communicate

        def after_fake_git_runs(proc: subprocess.Popen[str], *args: object, **kwargs: object) -> object:
            _wait_for_child(proc, self.pidfile)
            started.append(time.monotonic())
            return communicate(proc, *args, **kwargs)

        with mock.patch.object(subprocess.Popen, "communicate", after_fake_git_runs):
            result = self.store._git("ls-remote", "--refs", "origin", "refs/heads/main", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("timed out", result.stderr)
        _assert_timeout_returns_promptly(self, started[0])

    def test_git_gets_slow_transfer_guard_without_overriding_an_existing_value(self) -> None:
        echo_git = Path(self.store.repo_path).parent / "echo-bin" / "git"
        echo_git.parent.mkdir()
        echo_git.write_text("#!/bin/sh\necho \"$GIT_HTTP_LOW_SPEED_LIMIT $GIT_HTTP_LOW_SPEED_TIME\"\n", encoding="utf-8")
        echo_git.chmod(0o755)
        path = f"{echo_git.parent}{os.pathsep}{os.environ['PATH']}"
        with mock.patch.dict(os.environ, {"PATH": path, "GIT_HTTP_LOW_SPEED_TIME": "5"}):
            os.environ.pop("GIT_HTTP_LOW_SPEED_LIMIT", None)
            result = self.store._git("fetch", "origin")
        self.assertEqual(result.stdout.strip(), "1000 5")


class OtherRemoteGitCallsTest(unittest.TestCase):
    def test_merge_flow_aborts_stalled_transfers(self) -> None:
        sys.path.insert(0, str(ROOT / "chain"))  # merge_flow imports the chain's github module by bare name
        from chain import merge_flow

        self.assertEqual(merge_flow._ENV["GIT_HTTP_LOW_SPEED_LIMIT"], "1000")
        self.assertEqual(merge_flow._ENV["GIT_HTTP_LOW_SPEED_TIME"], "30")


class TimedOutOutcomeTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        subprocess.run(["git", "init", "--quiet", str(self.root / "repo")], check=True)
        self.store = GitPushRefStore(self.root / "repo")

    def test_timed_out_push_is_an_unknown_outcome_not_a_lost_race(self) -> None:
        # The killed push may still land, so a third value on origin proves nothing about this write.
        ref = f"{shared_authority.CLAIM_REF_PREFIX}/pr-1"
        old, new, other = "a" * 40, "b" * 40, "c" * 40
        timed_out = subprocess.CompletedProcess([], 124, "", "git push timed out after 60s")
        with mock.patch.object(self.store, "_git", return_value=timed_out), \
                mock.patch.object(self.store, "read_ref", return_value=other), \
                self.assertRaises(shared_authority.UnknownRefOutcome):
            self.store.compare_and_swap({ref: (old, new)})

    def test_timed_out_push_with_unreadable_remote_is_an_unknown_outcome(self) -> None:
        ref = f"{shared_authority.CLAIM_REF_PREFIX}/pr-1"
        timed_out = subprocess.CompletedProcess([], 124, "", "git push timed out after 60s")
        with mock.patch.object(self.store, "_git", return_value=timed_out), \
                mock.patch.object(self.store, "read_ref", side_effect=RefStoreError("ls-remote failed")), \
                self.assertRaises(shared_authority.UnknownRefOutcome) as caught:
            self.store.compare_and_swap({ref: ("a" * 40, "b" * 40)})
        self.assertIsInstance(caught.exception.__cause__, RefStoreError)

    def test_failed_push_with_unreadable_remote_keeps_the_refstore_error(self) -> None:
        ref = f"{shared_authority.CLAIM_REF_PREFIX}/pr-1"
        rejected = subprocess.CompletedProcess([], 1, "", "remote rejected")
        with mock.patch.object(self.store, "_git", return_value=rejected), \
                mock.patch.object(self.store, "read_ref", side_effect=RefStoreError("ls-remote failed")), \
                self.assertRaises(RefStoreError) as caught:
            self.store.compare_and_swap({ref: ("a" * 40, "b" * 40)})
        self.assertNotIsInstance(caught.exception, shared_authority.UnknownRefOutcome)

    def test_timed_out_object_check_is_an_error_not_a_missing_object(self) -> None:
        timed_out = subprocess.CompletedProcess([], 124, "", "git cat-file timed out after 60s")
        with mock.patch.object(self.store, "_git", return_value=timed_out), \
                self.assertRaisesRegex(RefStoreError, "timed out"):
            self.store._has_object("a" * 40)

    def test_timeout_also_kills_the_transport_child(self) -> None:
        pidfile = self.root / "child.pid"
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        fake_git = fake_bin / "git"
        fake_git.write_text(f"#!/bin/sh\nsleep 600 &\necho $! > {pidfile}\nwait\n", encoding="utf-8")
        fake_git.chmod(0o755)
        communicate = subprocess.Popen.communicate

        def once_the_child_runs(proc: subprocess.Popen[str], *args: object, **kwargs: object) -> object:
            _wait_for_child(proc, pidfile)
            return communicate(proc, *args, **kwargs)

        with mock.patch.object(shared_authority, "GIT_TIMEOUT_SECONDS", 1), \
                mock.patch.object(subprocess.Popen, "communicate", once_the_child_runs), \
                mock.patch.dict(os.environ, {"PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}"}):
            self.store._git("push", "origin", check=False)
        child = int(pidfile.read_text())
        for _ in range(1200):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        os.kill(child, 9)
        self.fail("the transport child outlived the timed-out git call")


def _kill_quietly(pid: int) -> None:
    with suppress(ProcessLookupError):
        os.kill(pid, signal.SIGKILL)


class GitProcessTreeTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        subprocess.run(["git", "init", "--quiet", str(self.root / "repo")], check=True)
        self.store = GitPushRefStore(self.root / "repo")
        self.fake_bin = self.root / "bin"
        self.fake_bin.mkdir()
        self.pidfile = self.root / "child.pid"
        patch = mock.patch.dict(os.environ, {"PATH": f"{self.fake_bin}{os.pathsep}{os.environ['PATH']}"})
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self._kill_recorded_pid)

    def _write_fake_git(self, script: str) -> None:
        fake_git = self.fake_bin / "git"
        fake_git.write_text(f"#!/bin/sh\n{script}", encoding="utf-8")
        fake_git.chmod(0o755)

    def _kill_recorded_pid(self) -> None:
        if self.pidfile.exists():
            _kill_quietly(int(self.pidfile.read_text()))

    def test_timeout_does_not_wait_for_a_descendant_that_holds_the_pipes(self) -> None:
        # The grandchild leaves git's process group with setsid and keeps the stdout and stderr pipes open. It writes its
        # number after that, and git's time limit starts only then: a busy computer needs seconds to start it (#837).
        code = "import os,sys,time; os.setsid(); open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(300)"
        self._write_fake_git(f"{shlex.join([sys.executable, '-c', code, str(self.pidfile)])} &\nwait\n")
        communicate, started = subprocess.Popen.communicate, []

        def once_the_grandchild_runs(proc: subprocess.Popen[str], *args: object, **kwargs: object) -> object:
            _wait_for_child(proc, self.pidfile)
            started.append(time.monotonic())
            return communicate(proc, *args, **kwargs)

        with mock.patch.object(shared_authority, "GIT_TIMEOUT_SECONDS", 1), \
                mock.patch.object(subprocess.Popen, "communicate", once_the_grandchild_runs):
            result = self.store._git("push", "origin", check=False)
        self.assertLess(time.monotonic() - started[0], 120)  # the grandchild sleeps for 300
        self.assertEqual(result.returncode, shared_authority.GIT_TIMEOUT_RC)
        os.kill(int(self.pidfile.read_text()), 0)  # still alive, so it really did hold the pipes open

    def test_interrupt_while_waiting_kills_git(self) -> None:
        self._write_fake_git("exec sleep 30\n")
        children: list[subprocess.Popen[str]] = []

        def interrupted(proc: subprocess.Popen[str], *args: object, **kwargs: object) -> None:
            children.append(proc)
            raise KeyboardInterrupt

        with mock.patch.object(subprocess.Popen, "communicate", interrupted), self.assertRaises(KeyboardInterrupt):
            self.store._git("fetch", "origin")
        self.addCleanup(_kill_quietly, children[0].pid)
        with self.assertRaises(ProcessLookupError):
            os.kill(children[0].pid, 0)


class GitEnvironmentTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        subprocess.run(["git", "init", "--quiet", str(root / "repo")], check=True)
        self.store = GitPushRefStore(root / "repo")
        # The fake git reports the three settings it was started with.
        fake_bin = root / "bin"
        fake_bin.mkdir()
        fake_git = fake_bin / "git"
        fake_git.write_text(
            '#!/bin/sh\nprintf "%s|%s|%s\\n" "$GIT_TERMINAL_PROMPT" "$GIT_SSH_COMMAND" "$GIT_SSH"\n',
            encoding="utf-8",
        )
        fake_git.chmod(0o755)
        patch = mock.patch.dict(os.environ, {"PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}"})
        patch.start()
        self.addCleanup(patch.stop)
        for name in ("GIT_TERMINAL_PROMPT", "GIT_SSH_COMMAND", "GIT_SSH"):
            os.environ.pop(name, None)

    def test_unattended_git_is_told_not_to_prompt(self) -> None:
        result = self.store._git("fetch", "origin")
        # GIT_SSH_COMMAND stays unset so a host's core.sshCommand keeps working.
        self.assertEqual(result.stdout.strip(), "0||")

    def test_caller_prompt_and_ssh_settings_are_kept(self) -> None:
        for env, expected in (
            ({"GIT_TERMINAL_PROMPT": "1", "GIT_SSH": "/opt/ssh-wrapper"}, "1||/opt/ssh-wrapper"),
            ({"GIT_SSH_COMMAND": "ssh -i /keys/deploy"}, "0|ssh -i /keys/deploy|"),
        ):
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                self.assertEqual(self.store._git("fetch", "origin").stdout.strip(), expected)


    def test_inherited_ssh_askpass_force_is_overridden(self) -> None:
        # A GUI askpass would wait for a person until the timeout; unattended git never uses it.
        with mock.patch.dict(os.environ, {"SSH_ASKPASS_REQUIRE": "force", "SSH_ASKPASS": "/usr/bin/ssh-askpass"}):
            fake = Path(os.environ["PATH"].split(os.pathsep)[0]) / "git"
            fake.write_text('#!/bin/sh\nprintf "%s\\n" "$SSH_ASKPASS_REQUIRE"\n', encoding="utf-8")
            self.assertEqual(self.store._git("fetch", "origin").stdout.strip(), "never")

class CheckpointFetchTimeoutTest(unittest.TestCase):
    def test_checkpoint_fetch_is_bounded_and_never_prompts(self) -> None:
        sys.path.insert(0, str(ROOT / "chain"))
        from chain import shared_checkpoint

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        repo = root / "repo"
        subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
        real_git = subprocess.run(["sh", "-c", "command -v git"], capture_output=True, text=True, check=True).stdout.strip()
        fake_bin = root / "bin"
        fake_bin.mkdir()
        envfile = root / "fetch-env"
        pidfile = root / "fetch.pid"
        # Only `fetch` hangs, like a dead connection; every other git call is the real one.
        (fake_bin / "git").write_text(
            "#!/bin/sh\nfor a in \"$@\"; do if [ \"$a\" = fetch ]; then "
            f"printf '%s|%s' \"$GIT_TERMINAL_PROMPT\" \"$SSH_ASKPASS_REQUIRE\" > {envfile}; "
            f"echo $$ > {pidfile}; exec sleep 600; fi; done\n"
            f'exec {real_git} "$@"\n', encoding="utf-8")
        (fake_bin / "git").chmod(0o755)
        resource = {"repository": "o/r", "kind": "pr", "number": 1}
        ref = "refs/heads/pr-chain-staging/pr-1/run-a/run-b"
        # fetch_checkpoint imports the plain module, the one bin/pr-chain loads with chain/ on sys.path.
        import importlib

        plain_authority = importlib.import_module("shared_authority")
        started = []
        communicate = subprocess.Popen.communicate

        def after_fake_git_runs(proc: subprocess.Popen[str], *args: object, **kwargs: object) -> object:
            if isinstance(proc.args, (list, tuple)) and "fetch" in proc.args:
                _wait_for_child(proc, pidfile)
                started.append(time.monotonic())
            return communicate(proc, *args, **kwargs)

        with mock.patch.object(plain_authority, "GIT_TIMEOUT_SECONDS", 1), \
                mock.patch.object(subprocess.Popen, "communicate", after_fake_git_runs), \
                mock.patch.dict(os.environ, {"PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}"}), \
                mock.patch.object(shared_checkpoint, "_resource_payload",
                                  return_value={"repository": "o/r", "kind": "pr", "number": 1}), \
                self.assertRaisesRegex(shared_checkpoint.CheckpointError, "timed out"):
            shared_checkpoint.fetch_checkpoint(repo, ref, "a" * 40, resource=resource)
        self.assertLess(time.monotonic() - started[0], 10)
        self.assertEqual(envfile.read_text(), "0|never")


class GitTimeoutGuardTest(unittest.TestCase):
    def test_wait_for_child_fails_when_pid_marker_never_appears(self) -> None:
        class StillRunning:
            def poll(self) -> None:
                return None

        with tempfile.TemporaryDirectory() as raw:
            pidfile = Path(raw) / "child.pid"
            with mock.patch.object(time, "monotonic", side_effect=[0.0, 121.0]):
                with self.assertRaisesRegex(AssertionError, "child.pid"):
                    _wait_for_child(StillRunning(), pidfile)  # type: ignore[arg-type]

    def test_timeout_guard_does_not_run_another_test_case(self) -> None:
        guard_file = Path(__file__).with_name("test_issue_853_git_timeout_guard.py")
        guard_tree = ast.parse(guard_file.read_text(encoding="utf-8"))
        duplicate_calls = [
            node for node in ast.walk(guard_tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "run"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "case"
        ]
        self.assertFalse(duplicate_calls, "the timeout guard must not run GitHangTest again")


if __name__ == "__main__":
    unittest.main()
