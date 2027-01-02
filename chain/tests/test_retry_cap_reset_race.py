"""A retry reset waits for an in-flight needs-person label add."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import tempfile
import threading


def test_reset_while_pending_label_add_is_in_flight():
    root = pathlib.Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory() as tmp:
        work = pathlib.Path(tmp)
        os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
        os.environ["KIT_WORK"] = str(work)
        loader = importlib.machinery.SourceFileLoader("race_chain", str(root / "bin/pr-chain"))
        pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(pc)
        pc.WORK, pc.CLAIMS, pc.DRY = work, work / "claims", False
        pc.OUR_AUTHORS = {"author"}
        pc.post_needs_person_comment = lambda *args: None
        pc.set_state(42, head="abc", retries={"abc": pc.RETRY_CAP}, status="ERROR",
                     chain_label_pending=pc.NEEDS_PERSON_LABEL)

        loader = importlib.machinery.SourceFileLoader("race_board", str(root / "bin/pr-chain-board"))
        board = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(board)
        board.WORK = work
        board._chain_mod = lambda: pc

        add_started = threading.Event()
        allow_add = threading.Event()
        reset_started = threading.Event()
        remove_started = threading.Event()
        pending_clear_started = threading.Event()
        allow_pending_clear = threading.Event()
        labels = set()

        write_json_atomic = pc.write_json_atomic

        def write_state(path, data, **kwargs):
            if (path == pc.state_path(42) and data.get("chain_label") == pc.NEEDS_PERSON_LABEL
                    and data.get("chain_label_pending") == ""):
                pending_clear_started.set()
                assert allow_pending_clear.wait(600), "pending label state write was not released"
            return write_json_atomic(path, data, **kwargs)

        def sh(*args, **kwargs):
            if "--add-label" in args:
                add_started.set()
                assert allow_add.wait(600), "label add was not released"
                labels.add(args[-1])
            return subprocess.CompletedProcess(args, 0, "", "")

        def gh_write(args):
            if "--remove-label" in args:
                remove_started.set()
                labels.discard(args[-1])

        pc.sh = sh
        pc.write_json_atomic = write_state
        board.gh_write = gh_write
        board.gh_save = lambda: None
        pr = {"number": 42, "author": {"login": "author"}, "headRefName": "feature",
              "headRefOid": "abc", "labels": []}
        owner_result = []
        reset_result = []

        def retry_label():
            owner_result.append(pc.owner_reason(pr, ""))

        def reset_retries():
            reset_started.set()
            reset_result.append(board.reset_retries(42, {"head": "abc"}))

        label_thread = threading.Thread(target=retry_label)
        reset_thread = threading.Thread(target=reset_retries)
        label_thread.start()
        assert add_started.wait(120), "pending label retry did not start"
        reset_thread.start()
        assert reset_started.wait(120), "board reset did not start"
        reset_won_during_add = remove_started.wait(0.2)
        allow_add.set()
        assert pending_clear_started.wait(120), "pending label state clear did not start"
        reset_won_during_clear = remove_started.wait(0.2)
        allow_pending_clear.set()
        label_thread.join(120)
        reset_thread.join(120)
        assert not label_thread.is_alive() and not reset_thread.is_alive(), "label/reset threads did not finish"
        assert not reset_won_during_add, "reset removed the label while its add was still in flight"
        assert not reset_won_during_clear, "reset removed the label while its state write was still in flight"
        assert reset_result[0][0] == 200, reset_result
        st = json.loads(pc.state_path(42).read_text())
        assert not labels and not st.get("chain_label"), (owner_result, st, labels)


if __name__ == "__main__":
    test_reset_while_pending_label_add_is_in_flight()
