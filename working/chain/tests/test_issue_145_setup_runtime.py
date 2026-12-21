"""Checked fold setup commands preserve resource exhaustion diagnostics."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory(prefix="issue145-setup-") as tmp:
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=tmp)
    loader = importlib.machinery.SourceFileLoader("prchain_issue145_setup", str(root / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.pr_info = lambda _: {}
    pc.fold = lambda *_: (_ for _ in ()).throw(RuntimeError(
        "git -C /tmp/train fetch -q origin main: fatal: cannot write object: No space left on device"))
    result = pc.fold_or_red(1)
    assert isinstance(result, pc.FoldResource), result
print("issue 145 setup resource classification: PASS")
