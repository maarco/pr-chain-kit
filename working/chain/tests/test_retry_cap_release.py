"""Retry-cap label failures remain actionable and can be released from the board."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import tempfile

root = pathlib.Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory() as tmp:
    work = pathlib.Path(tmp)
    os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
    os.environ["KIT_WORK"] = str(work)
    loader = importlib.machinery.SourceFileLoader("retry_chain", str(root / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.WORK, pc.CLAIMS, pc.DRY = work, work / "claims", False
    pc.cleanup_pr = lambda *a, **k: None
    pc.release = lambda *a: None
    pc.ledger = lambda **k: None
    pc.set_state(42, head="abc", retries={"abc": pc.RETRY_CAP - 1})
    original_label = pc.chain_label
    def fail(*args):
        raise RuntimeError("rate limited")
    pc.chain_label = fail
    pc.die(42, "ERROR", "rate limited")
    st = json.loads(pc.state_path(42).read_text())
    assert st.get("chain_label_pending") == pc.NEEDS_PERSON_LABEL, st
    pc.chain_label = original_label
    loader = importlib.machinery.SourceFileLoader("retry_board", str(root / "bin/pr-chain-board"))
    board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(board)
    board.WORK = work
    board._chain_mod = lambda: pc
    board.gh_write = lambda args: None
    board.gh_save = lambda: None
    assert board.reset_retries(42, {"head": "wrong"})[0] == 409
    assert board.reset_retries(42, {"head": "abc"})[0] == 200
    st = json.loads(pc.state_path(42).read_text())
    assert st["retries"].get("abc", 0) == 0 and not st.get("chain_label_pending"), st
    assert board.reset_retries(42, {"head": "abc"})[0] == 409
print("retry-cap release checks passed")
