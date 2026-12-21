"""The board's Accept button adds status/accepted so the background loop builds the issue."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile


def load(root, work):
    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(work), PR_CHAIN_WT_ROOT=str(work / "wt"))
    loader = importlib.machinery.SourceFileLoader("prchain_accept_test", str(root / "bin/pr-chain"))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    mod.WORK, mod.DRY = work, False
    return mod


def main():
    root = pathlib.Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "chain"))
    import board_actions

    # the button exists for issues and runs `pr-chain accept <n>`
    accept = [a for a in board_actions.catalog([]) if a["id"] == "accept"]
    assert accept and accept[0]["scope"] == "issue" and accept[0]["label"] == "Accept issue", accept
    argv = board_actions.command([], "accept", 7, "/chain", sys.executable)[1]
    assert argv[-2:] == ["accept", "7"], argv
    assert [a["id"] for a in board_actions.catalog([])][:5] == ["pick", "run", "land", "build", "accept"]

    with tempfile.TemporaryDirectory(prefix="pr-chain-accept-") as raw:
        work = pathlib.Path(raw) / "work"
        work.mkdir()
        mod = load(root, work)
        calls = []

        def fake_run(args, **kwargs):
            calls.append(list(args))
            return subprocess.CompletedProcess(args, 0, "", "")

        mod.github.run = fake_run
        views = {}
        mod.gh_json = lambda *a: views[int(a[2])]

        views[7] = {"number": 7, "state": "OPEN", "labels": [{"name": "enhancement"}]}
        assert mod.cmd_accept(type("A", (), {"issue": 7})()) == 0
        assert calls == [["issue", "edit", "7", "-R", mod.REPO, "--add-label", "status/accepted"]], calls

        calls.clear()
        views[8] = {"number": 8, "state": "OPEN", "labels": [{"name": "status/accepted"}]}
        assert mod.cmd_accept(type("A", (), {"issue": 8})()) == 0 and not calls, calls  # already accepted: no write

        views[9] = {"number": 9, "state": "CLOSED", "labels": []}
        assert mod.cmd_accept(type("A", (), {"issue": 9})()) == 1 and not calls, calls  # closed: refused

        blocked = sorted(mod.BLOCK_LABELS)[0]
        views[10] = {"number": 10, "state": "OPEN", "labels": [{"name": blocked}]}
        assert mod.cmd_accept(type("A", (), {"issue": 10})()) == 1 and not calls, calls  # blocked label: refused

        views[11] = {"number": 11, "state": "OPEN", "labels": [{"name": "status/accepted"}, {"name": blocked}]}
        assert mod.cmd_accept(type("A", (), {"issue": 11})()) == 1 and not calls, calls  # accepted and blocked: refused
    print("board accept button: adds status/accepted, skips accepted, refuses closed and blocked: ok")


if __name__ == "__main__":
    main()
