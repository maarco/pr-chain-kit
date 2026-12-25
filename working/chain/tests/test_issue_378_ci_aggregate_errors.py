"""Required aggregate findings include setup errors from failed jobs (#378)."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import types
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix="issue378-") as tmp:
    root = Path(tmp)
    os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
    os.environ["KIT_PYTHON"] = sys.executable
    os.environ["KIT_WORK"] = str(root / "work")
    os.environ["PR_CHAIN_WT_ROOT"] = str(root / "wt")
    loader = importlib.machinery.SourceFileLoader("pc378", str(ROOT / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("pc378", loader))
    loader.exec_module(pc)
    annotation = "##[error]Invalid shell option: café"
    log = ("ci/tests\tComplete job\t2026-12-08T10:00:00Z ##[error]Process completed with exit code 1.\n"
           f"ci/macos\tSet up job\t2026-12-08T10:00:01Z {annotation}\n"
           "ci/linux\tRun tests\t2026-12-08T10:00:02Z FAILED tests/test_example.py::test_case\n"
           "ci/windows\tSet up job\t2026-12-08T10:00:03Z ##[error]Another setup error\n")

    def fake_sh(*args, **kwargs):
        output = "" if "--job" in args else log
        return types.SimpleNamespace(returncode=0, stderr="", stdout=output)

    pc.sh = fake_sh
    bad = [{"name": "ci/tests", "detailsUrl": "https://github.com/o/r/actions/runs/11/job/22"}]
    text = pc.ci_findings(378, 1, "a" * 40, bad).read_text()
    assert annotation in text, f"dependent job annotation missing from finding: {text}"
    assert "ci/macos" in text and "ci/windows" in text
    assert "##[error]Another setup error" in text
    assert "FAILED tests/test_example.py::test_case" in text
    assert "Process completed with exit code" not in text
print("PASS")
