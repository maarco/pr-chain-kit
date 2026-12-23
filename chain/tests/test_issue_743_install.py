"""#743: `pr-chain gateway install` puts the `gh` stand-in into a folder of its own and prints the one line for PATH; `uninstall`
takes it away again. A `gh` that is not the kit's is never touched, and no shell file is edited."""
import os
import pathlib
import subprocess
import tempfile
import unittest

from fake_github_rest import FakeGitHub, Host
from test_issue_744_install import wheels

READ = ["api", "repos/example-org/example-repo/issues/7"]


class Install(unittest.TestCase):
    def setUp(self):
        self.host = Host(FakeGitHub(), tuning={"gh_board_wait_max_seconds": 20})
        self.addCleanup(self.host.close)
        packages = tempfile.TemporaryDirectory(prefix="g743-wheels-")
        self.addCleanup(packages.cleanup)
        wheels(pathlib.Path(packages.name))
        self.offline = {"PIP_NO_INDEX": "1", "PIP_FIND_LINKS": packages.name, "PIP_CONFIG_FILE": "/dev/null"}
        self.gh = self.host.home / "s" / "bin" / "gh"

    def shell(self, line, command):
        return subprocess.run(["/bin/sh", "-c", f"{line}\n{command}"], env=self.host.env, cwd=self.host.home, capture_output=True,
                              text=True, timeout=60, check=False)

    def test_install_prints_the_line_for_path_and_uninstall_brings_the_real_gh_back(self):
        (self.host.home / ".zshrc").write_text("mine\n")
        done = self.host.gateway("install", **self.offline)
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = [line for line in done.stdout.splitlines() if line.startswith("export PATH=")]
        self.assertEqual(len(lines), 1, done.stdout)
        self.assertEqual((self.host.home / ".zshrc").read_text(), "mine\n")
        self.assertEqual(self.shell(lines[0], "command -v gh").stdout.strip(), str(self.gh))
        call = self.shell(lines[0], "gh " + " ".join(READ))
        self.assertEqual((call.returncode, call.stderr), (0, ""))
        self.assertIn("Title 7", call.stdout)
        self.assertTrue(list((self.host.sock.parent / "pycache").rglob("gh_line*.pyc")))  # it starts fast, and not from the kit's folder
        self.assertIn("gh api 1", self.host.run("pr-chain", "status").stdout)

        self.assertEqual(self.host.gateway("install", **self.offline).returncode, 0)  # its own one it replaces
        gone = self.host.gateway("uninstall")
        self.assertEqual(gone.returncode, 0, gone.stderr)
        self.assertFalse(self.gh.parent.exists())
        self.assertEqual(self.shell(lines[0], "command -v gh").stdout.strip(), str(self.host.home / "bin" / "gh"))
        self.assertEqual(self.host.gateway("uninstall").returncode, 0)

    def test_a_gh_that_is_not_the_kit_s_is_left_alone(self):
        self.gh.parent.mkdir(parents=True)
        self.gh.write_text("#!/bin/sh\necho mine\n")
        done = self.host.gateway("install", **self.offline)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(str(self.gh), done.stderr)
        self.assertFalse((self.host.sock.parent / "venv").exists())  # it says so before it does anything
        self.assertEqual(self.host.gateway("uninstall").returncode, 0)
        self.assertEqual(self.gh.read_text(), "#!/bin/sh\necho mine\n")

    def test_the_installed_gh_works_when_the_kit_or_its_python_is_gone(self):
        done = self.host.gateway("install", **self.offline)
        self.assertEqual(done.returncode, 0, done.stderr)
        text = self.gh.read_text()
        for name in ("kit", "python"):
            path = next(line for line in text.splitlines() if line.startswith(f"{name}="))
            self.gh.write_text(text.replace(path, f"{name}=/nowhere/{name}"))
            call = self.shell(f"PATH={self.gh.parent}{os.pathsep}$PATH", "gh " + " ".join(READ))
            self.assertEqual(call.returncode, 0, call.stderr)
            self.assertIn("Title 7", call.stdout)
            self.assertRegex(call.stderr, r"\Agh: pr-chain does not count this call: .+\n\Z")
            none = self.shell(f"PATH={self.gh.parent}", "gh --version")  # only itself on PATH: it must not start itself
            self.assertEqual(none.returncode, 127)


if __name__ == "__main__":
    unittest.main()
