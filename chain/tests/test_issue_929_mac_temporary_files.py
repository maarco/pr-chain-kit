"""#929: every night macOS deletes the files in its temporary folder that were last read more than three days ago.

A copy that keeps the dates of its source looks that old from its first minute on.
"""
import fixture_config  # noqa: F401,I001

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import template_config

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from chain.shared_worker import _copy_tree, isolated_command  # noqa: E402

OLD = time.time() - 10 * 24 * 60 * 60


class FreshCopies(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="issue-929-")
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.source = self.base / "source"
        (self.source / "sub").mkdir(parents=True)
        for name in ("old.txt", "sub/old.txt"):
            (self.source / name).write_text("ten days old")
            os.utime(self.source / name, (OLD, OLD))

    def assert_read_now(self, folder):
        files = {str(path.relative_to(folder)): path.stat() for path in folder.rglob("*") if path.is_file()}
        self.assertEqual([name for name, info in files.items() if info.st_atime < time.time() - 3600], [])
        return files

    def test_a_folder_copied_for_an_agent_counts_as_read_now(self):
        workspace = self.base / "workspace"
        workspace.mkdir()
        with isolated_command(["true"], workspace, read_only_paths=[self.source], backend="host") as worker:
            copies = list(worker.root.rglob("old.txt"))
            self.assertEqual(len(copies), 2)
            self.assert_read_now(worker.root)
            for copy in copies:  # Git and build tools compare this one
                self.assertAlmostEqual(copy.stat().st_mtime, OLD, delta=2)

    def test_a_copy_for_an_agent_never_looks_old_while_it_is_made(self):
        looked_old, real = [], os.utime

        def utime(path, *args, **kwargs):
            real(path, *args, **kwargs)
            if os.stat(path).st_atime < time.time() - 3600:  # the nightly clean-up could look at this moment
                looked_old.append(str(path))

        with patch.object(os, "utime", utime):
            _copy_tree(self.source, self.base / "copy")
        self.assertEqual(looked_old, [])

    def test_the_settings_a_test_copies_count_as_read_now(self):
        with patch.object(template_config, "TEMPLATE", self.source):
            template_config.copy_template(self.base / "config")
        self.assertIn("sub/old.txt", self.assert_read_now(self.base / "config"))

    def test_a_missing_file_of_commands_is_named_as_missing(self):
        script = ("import importlib.machinery, importlib.util, sys\n"
                  "loader = importlib.machinery.SourceFileLoader('pc', sys.argv[1])\n"
                  "pc = importlib.util.module_from_spec(importlib.util.spec_from_loader('pc', loader)); loader.exec_module(pc)\n"
                  "pc.COMMANDS_FILE.unlink(); pc.command_template('cmd:any')\n")
        result = subprocess.run([sys.executable, "-B", "-c", script, str(ROOT / "bin/pr-chain")], text=True, capture_output=True,
                                env={**os.environ, "PR_CHAIN_CONFIG": fixture_config.make()}, check=False)
        self.assertRegex(result.stderr, r"models\.json does not exist")


if __name__ == "__main__":
    unittest.main()
