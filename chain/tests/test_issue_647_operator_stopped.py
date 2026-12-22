"""A STOPPED run persists the operator hold in its PR state (#647)."""
import importlib.machinery
import importlib.util
import json
import os
import tempfile
from pathlib import Path

import fixture_config

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("operator_stopped_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)


def main():
    with tempfile.TemporaryDirectory(prefix="pr-chain-operator-stopped-") as raw_tmp:
        pc.WORK = Path(raw_tmp) / "work"
        pc.DRY = False
        pc.log = pc.ledger = pc.release = pc.cleanup_pr = lambda *args, **kwargs: None
        pc.chain_label = lambda *args, **kwargs: None
        pc.now = lambda: "2026-12-22T00:00:00Z"

        pc.die(647, "STOPPED", "STOP file")
        state_path = pc.state_path(647)
        state = json.loads(state_path.read_text(encoding="utf-8"))
        assert state.get("status") == "STOPPED", state
        assert state.get("operator_stopped") is True, f"STOPPED state did not persist its operator hold: {state}"

        pc.die(647, "STOPPED", "STOP file")
        state = json.loads(state_path.read_text(encoding="utf-8"))
        assert state.get("operator_stopped") is True, f"repeated STOPPED finalization cleared its operator hold: {state}"
    print("PASS: STOPPED persists operator_stopped=true")


if __name__ == "__main__":
    main()
