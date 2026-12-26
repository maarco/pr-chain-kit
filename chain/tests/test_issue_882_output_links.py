"""#882: a link that an agent leaves in its folder is left out. It no longer throws away the finished report.

Each test starts a real worker process in the real private folder of a host stage. Only the model is a stand-in.
"""
from __future__ import annotations

import os
import shutil
import sys
import unittest
from unittest.mock import patch

import test_shared_worker_entry as bench


@unittest.skipUnless(shutil.which("bwrap") or shutil.which("sandbox-exec"),
                     "a host review requires the platform's normal read-only wrapper")
class OutputLinks(unittest.TestCase):
    setUpClass = classmethod(bench.SharedWorkerEntryTest.setUpClass.__func__)
    setUp = bench.SharedWorkerEntryTest.setUp
    _patched_cli = bench.SharedWorkerEntryTest._patched_cli

    def stage(self, role, script):
        """Run `script` as the agent of this stage; `out` is its output folder and `secret` a folder outside of it."""
        secret = self.root / "secret"
        secret.mkdir(exist_ok=True)
        (secret / "key.txt").write_text("host file")
        head = f"from pathlib import Path\nout, secret = Path({str(self.outdir)!r}), Path({str(secret)!r})\n"
        pc, said = self.pc, []
        with self._patched_cli(head + script, runner_config={"type": "host"}, executable=sys.executable), \
             patch.object(pc, "CHECKOUT", self.workspace), patch.object(pc, "WT_ROOT", self.workspace.parent), \
             patch.object(pc, "wt_for", return_value=self.workspace), patch.object(pc, "log", said.append):
            result = pc._run_shared_agent(role, "fixture:model", self.brief, self.workspace, self.outdir,
                                          7, None, None, dict(os.environ), "fixture prompt")
        return result, (self.outdir / "err.txt").read_text(), said

    def test_the_verdict_arrives_and_the_link_does_not(self):
        result, err, said = self.stage("review", (
            "(out / 'review-copy/bin').mkdir(parents=True)\n"
            "(out / 'review-copy/bin/p').symlink_to(secret / 'key.txt')\n"
            "(out / 'verdict.md').write_text('PASS\\n')\n"))
        self.assertEqual(result["rc"], 0, err)
        self.assertEqual((self.outdir / "verdict.md").read_text(), "PASS\n")
        self.assertFalse((self.outdir / "review-copy").exists())
        self.assertTrue(any("review-copy/bin/p" in line for line in said), said)

    def test_nothing_below_a_linked_folder_arrives(self):
        result, err, _said = self.stage("review", (
            "(out / 'probes').mkdir()\n"
            "(out / 'probes/probe.py').write_text('ordinary probe')\n"
            "(out / 'probes/outside').symlink_to(secret, target_is_directory=True)\n"
            "(out / 'verdict.md').write_text('PASS\\n')\n"))
        self.assertEqual(result["rc"], 0, err)
        self.assertEqual((self.outdir / "probes/probe.py").read_text(), "ordinary probe")
        self.assertFalse((self.outdir / "probes/outside").exists())

    def test_a_probe_folder_that_is_a_link_itself_is_left_out(self):
        result, err, _said = self.stage("review", (
            "(out / 'probes').symlink_to(secret, target_is_directory=True)\n"
            "(out / 'verdict.md').write_text('PASS\\n')\n"))
        self.assertEqual(result["rc"], 0, err)
        self.assertEqual((self.outdir / "verdict.md").read_text(), "PASS\n")
        self.assertFalse((self.outdir / "probes").exists())

    def test_a_report_that_is_a_link_is_refused_by_name(self):
        for role, name in (("review", "verdict.md"), ("fix", "fix-report.md"), ("ui", "ui-verdict.md")):
            with self.subTest(role=role):
                result, err, _said = self.stage(role, f"(out / {name!r}).symlink_to(secret / 'key.txt')\n")
                self.assertEqual(result["rc"], 125, err)
                self.assertIn(f"symlink in output: {name}", err)
                self.assertFalse((self.outdir / name).exists())

    def test_linked_screenshots_are_refused(self):
        for link in ("shots", "shots/page.png"):
            with self.subTest(link=link):
                result, err, _said = self.stage("ui", (
                    "(out / 'ui-verdict.md').write_text('PASS\\n')\n"
                    f"(out / {link!r}).parent.mkdir(exist_ok=True)\n(out / {link!r}).symlink_to(secret)\n"))
                self.assertEqual(result["rc"], 125, err)
                self.assertIn(f"symlink in output: {link}", err)
                self.assertFalse((self.outdir / "ui-verdict.md").exists())


if __name__ == "__main__":
    unittest.main()
