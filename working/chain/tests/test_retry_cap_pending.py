"""A failed label response is retried and never mistaken for a human release."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import tempfile

root = pathlib.Path(__file__).resolve().parents[2]
with tempfile.TemporaryDirectory() as tmp:
    work = pathlib.Path(tmp)
    os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
    os.environ["KIT_WORK"] = str(work)
    loader = importlib.machinery.SourceFileLoader("pending_chain", str(root / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.WORK, pc.CLAIMS, pc.DRY = work, work / "claims", False
    pc.OUR_AUTHORS = {"author"}
    pc.cleanup_pr = lambda *a, **k: None
    pc.release = lambda *a: None
    pc.ledger = lambda **k: None
    pc.post_needs_person_comment = lambda *a: None
    reject = [True]
    def sh(*args, **kwargs):
        failed = reject[0] and "--add-label" in args
        return subprocess.CompletedProcess(args, int(failed), "", "rate limited" if failed else "")
    pc.sh = sh
    pc.set_state(42, head="abc", retries={"abc": pc.RETRY_CAP - 1})
    pc.die(42, "ERROR", "rate limited")
    st = json.loads(pc.state_path(42).read_text())
    assert st.get("chain_label_pending") == pc.NEEDS_PERSON_LABEL, st
    pr = {"number": 42, "author": {"login": "author"}, "headRefName": "feature", "headRefOid": "abc", "labels": []}
    assert "pending" in pc.owner_reason(pr, "")
    reject[0] = False
    assert "just applied" in pc.owner_reason(pr, "")
    st = json.loads(pc.state_path(42).read_text())
    assert st["chain_label"] == pc.NEEDS_PERSON_LABEL and not st.get("chain_label_pending"), st
    pr["labels"] = [{"name": pc.NEEDS_PERSON_LABEL}]
    assert "remove" in pc.owner_reason(pr, "")
print("pending label retries: passed")
