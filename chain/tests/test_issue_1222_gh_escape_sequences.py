"""A red job's direct Actions log remains readable when gh guards escape sequences."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STILL_RUNNING = "run 456 is still in progress; logs will be available when it is complete"
ANSI_LOG = "\x1b[31m2026-12-31T04:20:57Z FAIL chain/tests/test_x.py::test_red\x1b[0m\n"


def completed(returncode=0, stdout="", stderr=""):
    return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class EscapeSequenceLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="issue1222-")
        self.addCleanup(self.tmp.cleanup)
        self.old_env = {key: os.environ.get(key) for key in
                        ("PR_CHAIN_CONFIG", "KIT_PYTHON", "KIT_WORK", "PR_CHAIN_WT_ROOT")}
        self.addCleanup(self.restore_env)
        root = Path(self.tmp.name)
        os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_PYTHON=sys.executable,
                          KIT_WORK=str(root / "work"), PR_CHAIN_WT_ROOT=str(root / "wt"))
        loader = importlib.machinery.SourceFileLoader("pc1222", str(ROOT / "bin/pr-chain"))
        pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("pc1222", loader))
        loader.exec_module(pc)
        pc.DRY = False
        self.pc = pc

    def restore_env(self):
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_open_run_api_refusal_is_bypassed_and_ansi_is_removed_from_findings(self):
        calls = []

        def fake_sh(*args, **kwargs):
            calls.append(args)
            if args[:3] == ("gh", "run", "view"):
                return completed(1, stderr=STILL_RUNNING)
            if args[:2] == ("gh", "api"):
                if "--allow-escape-sequences" not in args:
                    return completed(
                        1,
                        stderr=("the response contains terminal escape sequences; pass "
                                "--allow-escape-sequences to output it anyway"),
                    )
                return completed(stdout=ANSI_LOG)
            return completed(97, stderr=f"unexpected command: {args}")

        self.pc.sh = fake_sh
        check = {"name": "ci/tests", "detailsUrl":
                 "https://github.com/o/r/actions/runs/456/job/789"}
        finding = self.pc.ci_findings(1222, 1, "a" * 40, [check]).read_text()

        self.assertIn("FAIL chain/tests/test_x.py::test_red", finding)
        self.assertNotIn("\x1b[", finding)
        api_call = next(call for call in calls if call[:2] == ("gh", "api"))
        self.assertIn("--allow-escape-sequences", api_call)


if __name__ == "__main__":
    unittest.main()
