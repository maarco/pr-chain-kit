"""Record a successful old-label removal when adding the replacement fails."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import tempfile


def main():
    root = pathlib.Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory(prefix="pr-chain-label-transition-") as raw_tmp:
        work = pathlib.Path(raw_tmp) / "work"
        work.mkdir()
        os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
        os.environ["KIT_WORK"] = str(work)
        os.environ["PR_CHAIN_WT_ROOT"] = str(work / "wt")
        loader = importlib.machinery.SourceFileLoader("prchain_partial_label_test", str(root / "bin/pr-chain"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_partial_label_test", loader))
        loader.exec_module(mod)
        mod.WORK, mod.CLAIMS, mod.WT_ROOT, mod.DRY = work, work / "claims", work / "wt", False
        mod.cleanup_pr = lambda *args, **kwargs: None
        calls = []

        def fake_sh(*args, **kwargs):
            calls.append(args)
            if args[:3] == ("gh", "pr", "edit") and "--add-label" in args:
                return subprocess.CompletedProcess(args, 1, "", "label rejected")
            return subprocess.CompletedProcess(args, 0, "", "")

        mod.sh = fake_sh
        mod.set_state(25, status="POLICY-HOLD", why="manual hold", head="abc123", chain_label="chain/resting")
        mod.chain_label(25, "chain/needs-person")
        state = json.loads(mod.state_path(25).read_text(encoding="utf-8"))
        event = state.get("label_event") or {}
        assert state.get("chain_label") == "", state
        assert event.get("from") == "chain/resting" and event.get("to") == "", event
        assert state.get("label_history", [])[-1] == event, state
        assert not [call for call in calls if call[:3] == ("gh", "pr", "comment")], calls
    print("partial label failure: successful removal recorded, failed replacement not claimed: ok")


if __name__ == "__main__":
    main()
