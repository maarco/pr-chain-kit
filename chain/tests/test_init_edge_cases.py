"""Edge cases for ``pr-chain init`` that need real concurrent CLI processes."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]


class TestConcurrentInit(unittest.TestCase):
    def test_two_init_calls_at_once_fail_cleanly(self):
        with tempfile.TemporaryDirectory(prefix="issue821-init-") as scratch:
            root = pathlib.Path(scratch)
            destination = root / "new-config"
            checkout = root / "checkout"
            checkout.mkdir()
            home = root / "home"
            home.mkdir()
            tools = root / "tools"
            tools.mkdir()
            for name in ("git", "gh", "codex"):
                tool = tools / name
                tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                tool.chmod(0o755)

            hook = root / "hook"
            hook.mkdir()
            (hook / "sitecustomize.py").write_text(
                '''import os, pathlib, time
_real_exists = pathlib.Path.exists
_real_rename = os.rename
_local = {"checks": 0}
def sync(barrier, pid):
    barrier.mkdir(exist_ok=True)
    (barrier / str(pid)).touch()
    deadline = time.monotonic() + 15
    while len(list(barrier.iterdir())) < 2 and time.monotonic() < deadline:
        time.sleep(.01)
    if len(list(barrier.iterdir())) < 2:
        raise TimeoutError("both init processes did not reach synchronization point")
def synchronized_exists(self):
    target = os.environ.get("PR_CHAIN_TEST_TARGET")
    if target and self.resolve() == pathlib.Path(target).resolve():
        _local["checks"] += 1
        if _local["checks"] <= 2:
            sync(pathlib.Path(target + ".check" + str(_local["checks"])), os.getpid())
    return _real_exists(self)
def synchronized_rename(src, dst, *args, **kwargs):
    target = os.environ.get("PR_CHAIN_TEST_TARGET")
    if target and pathlib.Path(dst).resolve() == pathlib.Path(target).resolve() and pathlib.Path(src).name == "config":
        sync(pathlib.Path(target + ".rename"), os.getpid())
    return _real_rename(src, dst, *args, **kwargs)
pathlib.Path.exists = synchronized_exists
os.rename = synchronized_rename
''',
                encoding="utf-8",
            )

            env = {
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(root / "xdg"),
                "PATH": str(tools),
                "PYTHONPATH": os.pathsep.join((str(hook), str(ROOT))),
                "PR_CHAIN_TEST_TARGET": str(destination),
            }
            answers = f"sample/project\n{checkout}\nalice\nreview-bot\nci/tests\n"
            command = [sys.executable, "-B", "-m", "pr_chain_kit.cli", "init", str(destination)]
            processes = [
                subprocess.Popen(
                    command,
                    cwd=checkout,
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for _ in range(2)
            ]
            for process in processes:
                self.assertIsNotNone(process.stdin)
                process.stdin.write(answers)
                process.stdin.close()
            results = []
            try:
                for process in processes:
                    stdout, stderr = process.communicate(timeout=30)
                    results.append((process.returncode, stdout, stderr))
            except subprocess.TimeoutExpired:
                for process in processes:
                    process.kill()
                for process in processes:
                    process.communicate()
                self.fail("concurrent init processes did not finish")

            combined = "\n".join(stdout + stderr for _, stdout, stderr in results)
            self.assertEqual(sorted(code for code, _, _ in results), [0, 1], combined)
            self.assertEqual(combined.count("already exists; edit the files in it"), 1, combined)
            self.assertNotIn("Traceback (most recent call last):", combined)
            self.assertTrue((destination / "config.json").is_file())


if __name__ == "__main__":
    raise SystemExit(unittest.main())
