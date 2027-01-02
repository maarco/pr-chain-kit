"""#929: every night macOS deletes the files in its temporary folder that were last read more than three days ago.

A copy that keeps the dates of its source looks that old from its first minute on.
"""
import fixture_config  # noqa: I001

import errno
import importlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import template_config

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
shared_worker = importlib.import_module("chain.shared_worker")
_copy_tree, isolated_command = vars(shared_worker)["_copy_tree"], shared_worker.isolated_command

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

    def test_a_file_changed_during_copy_keeps_the_copied_mtime(self):
        source_file = self.source / "old.txt"
        real_copy, real_copy2 = shutil.copy, shutil.copy2

        def change_then_copy(copy_function, source, destination, **kwargs):
            Path(source).write_text("updated during copy")
            os.utime(source, (time.time(), time.time()))
            return copy_function(source, destination, **kwargs)

        with patch.object(shutil, "copy", side_effect=lambda src, dst, **kw: change_then_copy(real_copy, src, dst, **kw)), \
             patch.object(shutil, "copy2", side_effect=lambda src, dst, **kw: change_then_copy(real_copy2, src, dst, **kw)):
            copied = self.base / "copy"
            _copy_tree(self.source, copied)

        copied_file = copied / "old.txt"
        self.assertEqual(copied_file.read_text(), "updated during copy")
        self.assertAlmostEqual(copied_file.stat().st_mtime, source_file.stat().st_mtime, delta=2)

    @unittest.skipUnless(hasattr(os, "setxattr"), "Python reads and writes extended attributes on Linux only")
    def test_a_copy_for_an_agent_preserves_extended_attributes(self):
        attribute = "user.pr_chain_test"
        source_file = self.source / "old.txt"
        os.setxattr(source_file, attribute, b"preserve-me")
        copied = self.base / "copy"
        _copy_tree(self.source, copied)
        self.assertEqual(os.getxattr(copied / "old.txt", attribute), b"preserve-me")

    def test_an_agent_copy_ignores_unsupported_file_flags(self):
        source_file = self.source / "old.txt"
        real_stat = Path.stat
        source_stat = real_stat(source_file)
        fake_stat = SimpleNamespace(st_mode=source_stat.st_mode, st_mtime_ns=source_stat.st_mtime_ns, st_flags=0)

        def path_stat(path, *args, **kwargs):
            return fake_stat if path == source_file else real_stat(path, *args, **kwargs)

        copied = self.base / "copy"
        with patch.object(Path, "stat", path_stat), \
             patch.object(os, "chflags", side_effect=OSError(errno.ENOTSUP, "unsupported"), create=True):
            _copy_tree(self.source, copied)
        self.assertEqual((copied / "old.txt").read_text(), "ten days old")

    def test_the_settings_a_test_copies_count_as_read_now(self):
        with patch.object(template_config, "TEMPLATE", self.source):
            template_config.copy_template(self.base / "config")
        self.assertIn("sub/old.txt", self.assert_read_now(self.base / "config"))

    @unittest.skipUnless(hasattr(os, "setxattr"), "Python reads and writes extended attributes on Linux only")
    def test_a_test_template_copy_preserves_extended_attributes(self):
        attribute = "user.pr_chain_test"
        source_file = self.source / "old.txt"
        os.setxattr(source_file, attribute, b"preserve-me")
        with patch.object(template_config, "TEMPLATE", self.source):
            template_config.copy_template(self.base / "config")
        self.assertEqual(os.getxattr(self.base / "config" / "old.txt", attribute), b"preserve-me")

    def test_a_template_copy_ignores_unsupported_file_flags(self):
        source_file = self.source / "old.txt"
        real_stat = os.stat
        source_stat = real_stat(source_file)
        fake_stat = SimpleNamespace(st_mode=source_stat.st_mode, st_atime_ns=source_stat.st_atime_ns,
                                    st_mtime_ns=source_stat.st_mtime_ns, st_flags=0,
                                    st_ino=source_stat.st_ino, st_dev=source_stat.st_dev)

        def os_stat(path, *args, **kwargs):
            return fake_stat if os.fspath(path) == os.fspath(source_file) else real_stat(path, *args, **kwargs)

        with patch.object(os, "stat", os_stat), \
             patch.object(os, "chflags", side_effect=OSError(errno.ENOTSUP, "unsupported"), create=True):
            template_config._copy_file(source_file, self.base / "copy")
        self.assertEqual((self.base / "copy").read_text(), "ten days old")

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
