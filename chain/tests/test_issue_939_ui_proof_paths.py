"""The UI review ready command keeps browser proof paths relative to the frontend folder."""
import importlib.machinery
import importlib.util
import os
import shlex
import tempfile
from pathlib import Path
from types import SimpleNamespace

import fixture_config

root = Path(__file__).resolve().parents[2]

with tempfile.TemporaryDirectory(prefix="ui-proof-paths-") as tmp:
    tmp_path = Path(tmp)
    proofs = (
        "frontend/tests/direct.browser.mjs",
        "frontend/tests/acceptance/nested.browser.mjs",
        "shared/outside.browser.mjs",
    )
    for proof in proofs:
        path = tmp_path / proof
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("// browser proof\n", encoding="utf-8")

    os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(tmp_path / "work"))
    loader = importlib.machinery.SourceFileLoader("prchain_issue_939", str(root / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    pc.CFG = SimpleNamespace(ui_proof_re=r".+\.browser\.mjs$", ui_frontend_dir="frontend",
                             playwright_browsers=None, agent_env={})
    pc.CHECKOUT = tmp_path
    pc.WORK = tmp_path
    rows = "".join(f"1\t0\t{proof}\n" for proof in proofs)

    def fake_sh(*args, **_kwargs):
        if "--numstat" in args:
            return SimpleNamespace(stdout=rows)
        if "-U0" in args:
            return SimpleNamespace(stdout="")
        if "show" in args:
            return SimpleNamespace(stdout="")
        raise AssertionError(args)

    pc.sh = fake_sh
    focus = pc.ui_focus(939, {"title": "proof paths", "body": ""}, "main", "head", tmp_path / "proof-output")
    ready = [line for line in focus.splitlines() if "Ready command" in line]
    commands = [shlex.split(line.rsplit("`", 2)[1]) for line in ready]
    node_paths = [command[command.index("node") + 1] for command in commands]
    expected = ("tests/direct.browser.mjs", "tests/acceptance/nested.browser.mjs", "../shared/outside.browser.mjs")
    assert tuple(node_paths) == expected, (node_paths, expected)
    assert all((tmp_path / "frontend" / path).resolve().is_file() for path in node_paths), node_paths

    space_proof = "frontend/tests/acceptance with space/nested.browser.mjs"
    space_path = tmp_path / space_proof
    space_path.parent.mkdir(parents=True, exist_ok=True)
    space_path.write_text("// browser proof\n", encoding="utf-8")
    rows = "".join(f"1\t0\t{proof}\n" for proof in (proofs[0], proofs[1], space_proof))
    focus = pc.ui_focus(939, {"title": "proof paths", "body": ""}, "main", "head", tmp_path / "proof-output")
    ready = [line for line in focus.splitlines() if "Ready command" in line]
    command = shlex.split(ready[2].rsplit("`", 2)[1])
    node_path = command[command.index("node") + 1]
    assert node_path == "tests/acceptance with space/nested.browser.mjs", (node_path, command)

print("issue 939 UI proof paths: PASS")
