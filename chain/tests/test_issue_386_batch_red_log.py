"""#386: a red batch hands its fixer the failing tests, also when the required check only sums up other jobs."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
HEAD, BASE = "a" * 40, "b" * 40
SUMMARY = "ci/tests\tCheck results\t2026-12-30T20:45:42.44Z support webui: failure\n"
SIBLING = ("ci/tests (support, webui learn)\tRun\t2026-12-30T20:30:47.56Z PASS learn (112.6s)\n"
           "ci/tests (support, webui learn)\tRun\t2026-12-30T20:33:46.62Z FAIL home-provider-3353 (291.6s)\n")


def load_chain():
    loader = importlib.machinery.SourceFileLoader("prchain_386", str(ROOT / "bin/pr-chain"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_386", loader))
    loader.exec_module(module)
    return module


pc = load_chain()


def done(code=0, out="", err=""):
    return types.SimpleNamespace(returncode=code, stdout=out, stderr=err)


class BatchRedLog(unittest.TestCase):
    def seed(self, sh):
        """The findings file batch_red writes for a batch of one whose summary check is red."""
        rollup = [{"name": "ci/tests", "conclusion": "FAILURE",
                   "detailsUrl": "https://github.com/o/r/actions/runs/456/job/789"}]
        batch = {"pr": 900, "heads": {"17": HEAD}, "base": BASE}
        saved = []
        with (
            tempfile.TemporaryDirectory() as tmp, patch.object(pc, "WORK", Path(tmp)), patch.object(pc, "DRY", False),
            patch.object(pc, "sh", side_effect=sh), patch.object(pc, "batch_save", side_effect=saved.append),
            patch.object(pc, "batch_close", return_value=False),
            patch.object(pc, "base_remote_ref", return_value="origin/main"),
        ):
            (Path(tmp) / "prs" / "17").mkdir(parents=True)
            pc.batch_red(batch, ["ci/tests"], rollup, {17: HEAD}, [])
            return Path(saved[-1]["red"]["fix"]["seed"]).read_text()

    def test_the_failed_job_behind_a_summary_check_is_named(self):
        def sh(*args, **_kwargs):
            if args[:3] == ("gh", "run", "view"):
                return done(out=SUMMARY if "--job" in args else SIBLING + SUMMARY)
            return done(97, err=f"unexpected: {args}")

        text = self.seed(sh)
        self.assertIn("    ci/tests (support, webui learn): FAIL home-provider-3353 (291.6s)", text.splitlines())
        self.assertNotIn("PASS learn", text)
        self.assertEqual(sum(line.startswith("- P1 ") for line in text.splitlines()), 1)

    def test_an_unreadable_log_is_said_and_the_link_stays(self):
        text = self.seed(lambda *_args, **_kwargs: done(1, err="HTTP 502"))
        self.assertIn("    Log unavailable: HTTP 502", text.splitlines())
        self.assertIn("/actions/runs/456/job/789", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
