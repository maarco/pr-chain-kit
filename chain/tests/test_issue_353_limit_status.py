"""A GitHub rate limit must end a chain as a transient fetch failure, never as a PR error."""
import fixture_config  # noqa: E402,I001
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
    statuses = []

    def no_batch(*args):
        return ""

    def raise_limited(*args):
        raise pc.github.Limited("core", 1234567890)

    def record_status(pr, status, why):
        statuses.append(status)

    monkeypatch.setattr(pc, "batch_pr_reason", no_batch)
    monkeypatch.setattr(pc, "_run_chain_py", raise_limited)
    monkeypatch.setattr(pc, "die", record_status)
    with pytest.raises(pc.github.Limited):
        pc.run_chain(9353, SimpleNamespace(escalate_model=None, redesign_model=None,
                                           max_rounds=1, max_audits=1, max_ui=1))
    assert statuses == ["FETCH-FAILED"]
