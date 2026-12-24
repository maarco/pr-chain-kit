"""A fixer's brief holds the failing test of a check this host cannot run, however long the log is (#758)."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
HEAD = "a" * 40
BAD = [{"name": "tests (macos)", "detailsUrl": "https://github.com/o/r/actions/runs/11/job/22"}]
FAILURE = ["FAIL chain/tests/test_worker.py", "Traceback (most recent call last):",
           '  File "chain/tests/test_worker.py", line 32, in <module>', "    assert stop() == 0", "AssertionError: 1 != 0"]


def job_log(*lines, job="tests (macos)"):
    return "".join(f"{job}\tUNKNOWN STEP\t2026-12-23T22:15:15.0Z {line}\n" for line in lines)


def passing(count, prefix="ok"):
    return [f"ok   chain/tests/test_{prefix}_{i}.py" for i in range(count)]


class CutFindings(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="issue758-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        env = patch.dict(os.environ, {"PR_CHAIN_CONFIG": fixture_config.path(), "KIT_PYTHON": sys.executable,
                                      "KIT_WORK": str(self.root / "work"), "PR_CHAIN_WT_ROOT": str(self.root / "wt")})
        env.start()
        self.addCleanup(env.stop)
        loader = importlib.machinery.SourceFileLoader("pc758", str(ROOT / "bin/pr-chain"))
        self.pc = pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(pc)
        pc.WORK = self.root / "work"
        pc.DRY = False
        pc.ledger = lambda **_: None
        pc.log = lambda *_: None

    def findings(self, log, foreign=("tests (macOS)",)):
        self.pc.sh = lambda *_, **__: types.SimpleNamespace(returncode=0, stdout=log, stderr="")
        return self.pc.ci_findings(7, 1, HEAD, BAD, list(foreign) or None)

    def fixer_brief(self, verdict_path):
        pc, seen = self.pc, {}

        def run_agent(_role, _model, brief, _cwd, outdir, _pr, **_):
            seen.update(text=Path(brief).read_text(), folder=Path(outdir))
            return {"rc": 0}

        pc.run_agent = run_agent
        pc.branch_head = lambda *_: HEAD
        pc.fetch = lambda *_: "b" * 40
        pc.make_wt = lambda wt, _head: Path(wt).mkdir(parents=True, exist_ok=True)
        pc.contains_main = lambda *_: True
        pc.public_pr_body = pc.issues_text = lambda *_: ""
        pc.ci_evidence = lambda *_: ""
        pc.pr_body_guidance = lambda *_: ""
        pc.sh = lambda *_, **__: types.SimpleNamespace(returncode=0, stdout=HEAD, stderr="")
        pc.pr_info = lambda *_, **__: {"state": "OPEN", "isCrossRepository": False, "headRefName": "topic"}
        pc.fix(7, 1, "test", verdict_path, HEAD, HEAD)
        return seen["text"], seen["folder"]

    def test_failure_after_400_passing_lines_reaches_the_fixer(self):
        brief, folder = self.fixer_brief(self.findings(job_log(*passing(400), *FAILURE, *passing(90, "later"))))
        for line in FAILURE:
            self.assertIn(line, brief)
        self.assertIn("cut", brief)
        whole = folder / "findings-full.md"
        self.assertIn(str(whole), brief)
        self.assertIn("test_later_89.py", whole.read_text())

    def test_every_failing_test_is_named_before_the_context(self):
        second = ["FAIL chain/tests/test_second.py", *FAILURE[1:]]
        log = job_log(*passing(400), *FAILURE, *passing(60, "between"), *second, *passing(60, "later"))
        brief, _ = self.fixer_brief(self.findings(log))
        self.assertLess(brief.index("FAIL chain/tests/test_second.py"), brief.index("Traceback"))

    def test_pytest_failure_keeps_the_traceback_above_its_name(self):
        log = job_log(*passing(400), "____ test_path ____", *FAILURE[1:], "FAILED tests/test_path.py::test_path")
        brief, _ = self.fixer_brief(self.findings(log))
        self.assertIn("AssertionError: 1 != 0", brief)
        self.assertIn("FAILED tests/test_path.py::test_path", brief)

    def test_the_context_size_and_the_brief_size_are_settings(self):
        self.pc.LIM["failure_context_lines"] = 1
        text = self.findings(job_log(*passing(5), *FAILURE, *passing(5, "later"))).read_text()
        self.assertNotIn("assert stop() == 0", text.partition("Whole log")[0])
        self.pc.LIM["brief_findings_chars"] = float("inf")
        brief, folder = self.fixer_brief(self.findings(job_log(*passing(900))))
        self.assertIn("test_ok_899.py", brief)
        self.assertFalse((folder / "findings-full.md").exists())

    def test_a_disputed_finding_reaches_the_judge_with_its_failure(self):
        vp = self.findings(job_log(*passing(400), *FAILURE))
        self.pc.run_agent = lambda *_, **__: {"rc": 1}
        self.pc.escalate(7, 1, 24, dispute=(vp, "not mine"))
        texts = [f.read_text() for f in self.pc.WORK.glob("prs/7/esc-*/dispute.md")]
        self.assertEqual(len(texts), 1)
        self.assertIn("FAIL chain/tests/test_worker.py", texts[0])
        self.assertIn("findings-full.md", texts[0])

    def test_own_platform_findings_do_not_change(self):
        text = self.findings(job_log(*passing(400), *FAILURE), foreign=()).read_text()
        self.assertEqual(text.splitlines()[4:], ["    tests (macos): FAIL chain/tests/test_worker.py",
                                                 "    tests (macos): AssertionError: 1 != 0"])

    def test_work_root_is_scoped_to_each_case(self):
        self.assertEqual(self.pc.WORK, self.root / "work")


if __name__ == "__main__":
    unittest.main()
