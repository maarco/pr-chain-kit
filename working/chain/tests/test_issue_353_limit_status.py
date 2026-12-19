"""A GitHub rate limit raised at the start of a run must reach the caller of run_chain."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_rate_limit_does_not_end_pr_as_error(tmp_path, monkeypatch):
    monkeypatch.setenv("PR_CHAIN_CONFIG", fixture_config.path())
    monkeypatch.setenv("KIT_WORK", str(tmp_path / "work"))
    monkeypatch.setenv("PR_CHAIN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("GH_TOKEN", "ghp_" + "X" * 36)
    sys.path.insert(0, str(ROOT / "chain"))
    loader = importlib.machinery.SourceFileLoader("prchain_limit_status", str(ROOT / "bin/pr-chain"))
    spec = importlib.util.spec_from_loader("prchain_limit_status", loader)
    pc = importlib.util.module_from_spec(spec)
    loader.exec_module(pc)
    fixture_config.start_at_pr_steps()

    def raise_limited(*args):
        raise pc.github.Limited("core", 1234567890)

    monkeypatch.setattr(pc, "pr_info", raise_limited)  # the first per-PR GitHub read of the run
    with pytest.raises(pc.github.Limited):
        pc.run_chain(9353, SimpleNamespace(escalate_model=None, redesign_model=None,
                                           max_rounds=1, max_audits=1, max_ui=1))
