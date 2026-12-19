"""CI findings carry GitHub's ##[error] annotation lines, so a workflow error reaches the fixer with evidence (#315)."""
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
with tempfile.TemporaryDirectory(prefix="issue315-") as tmp:
    root = Path(tmp)
    os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
    os.environ["KIT_PYTHON"] = sys.executable
    os.environ["KIT_WORK"] = str(root / "work")
    os.environ["PR_CHAIN_WT_ROOT"] = str(root / "wt")
    loader = importlib.machinery.SourceFileLoader("pc315", str(ROOT / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("pc315", loader))
    loader.exec_module(pc)
    (pc.WORK / "prs" / "315").mkdir(parents=True)

    annotation = ("##[error]Invalid shell option. Shell must be a valid built-in (bash, sh, cmd, powershell, pwsh) "
                  "or a format string containing '{0}'")
    generic = "##[error]Process completed with exit code 1."
    log = (f"job\tInstall workspace\t2026-12-08T10:00:00.0Z {annotation}\n"
           f"job\tInstall workspace\t2026-12-08T10:00:01.0Z {generic}\n")
    pc.sh = lambda *c, **k: types.SimpleNamespace(returncode=0, stderr="", stdout=log)

    bad = [{"name": "ci/tests", "detailsUrl": "https://github.com/o/r/actions/runs/11/job/22"}]
    text = pc.ci_findings(315, 1, "a" * 40, bad).read_text()
    under_finding = text.partition("- P1 ci:0")[2]
    assert annotation in under_finding, f"annotation line missing from findings:\n{text}"
    assert generic not in text, f"generic exit-code line should be dropped:\n{text}"
print("PASS")
