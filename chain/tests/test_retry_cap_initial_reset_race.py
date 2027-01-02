"""Resetting retries during the initial cap write must stay released."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import tempfile
import threading


def test_reset_during_initial_cap_write_does_not_reapply_label():
    root = pathlib.Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as tmp:
        work = pathlib.Path(tmp)
        os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
        os.environ["KIT_WORK"] = tmp
        loader = importlib.machinery.SourceFileLoader("gap_chain", str(root / "bin/pr-chain"))
        pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(pc)
        pc.WORK, pc.CLAIMS, pc.DRY = work, work / "claims", False
        pc.ledger = lambda **kwargs: None
        pc.release = lambda *args: None
        pc.post_needs_person_comment = lambda *args: None

        labels = set()
        gap = threading.Event()
        proceed = threading.Event()
        real_set_state = pc.set_state

        def pause_after_capped_state(pr, **kwargs):
            state = real_set_state(pr, **kwargs)
            if threading.current_thread().name == "die-thread" and "status" in kwargs:
                gap.set()
                assert proceed.wait(600), "die() did not resume after the board reset"
            return state

        def sh(*args, **kwargs):
            if "--add-label" in args:
                labels.add(args[-1])
            return subprocess.CompletedProcess(args, 0, "", "")

        pc.set_state = pause_after_capped_state
        pc.sh = sh
        pc.set_state(42, head="abc", retries={"abc": pc.RETRY_CAP - 1})

        board_loader = importlib.machinery.SourceFileLoader("gap_board", str(root / "bin/pr-chain-board"))
        board = importlib.util.module_from_spec(
            importlib.util.spec_from_loader(board_loader.name, board_loader)
        )
        board_loader.exec_module(board)
        board.WORK = work
        board._chain_mod = lambda: pc
        board.gh_write = lambda args: labels.discard(args[-1])
        board.gh_save = lambda: None

        thread = threading.Thread(
            target=pc.die,
            args=(42, "ERROR", "rate limited"),
            name="die-thread",
        )
        thread.start()
        assert gap.wait(120), "die() did not reach the capped-state write"
        assert board.reset_retries(42, {"head": "abc"})[0] == 200
        proceed.set()
        thread.join(120)
        assert not thread.is_alive(), "die() did not finish"

        state = json.loads(pc.state_path(42).read_text())
        assert not labels and not state.get("chain_label"), (state, labels)


if __name__ == "__main__":
    test_reset_during_initial_cap_write_does_not_reapply_label()
