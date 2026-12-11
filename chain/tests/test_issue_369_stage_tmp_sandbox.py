"""Read-only stage agents can write to their private temporary directory."""
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

root = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "chain"))
with tempfile.TemporaryDirectory(prefix="stage-tmp-sandbox-") as scratch:
    base = Path(scratch).resolve()
    os.environ.update(PR_CHAIN_CONFIG=str(root / "chain/tests/test-config.toml"),
                      KIT_WORK=str(base / "work"), PR_CHAIN_WT_ROOT=str(base / "wt"))
    loader = importlib.machinery.SourceFileLoader("prchain_tmp_sandbox", str(root / "bin/pr-chain"))
    pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(pc)
    checkout = base / "checkout"
    stage = pc.WT_ROOT / "pr-369-r1-addendum"
    output = base / "output"
    for repo in (checkout, stage):
        repo.mkdir(parents=True)
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    pc.CHECKOUT = checkout
    pc.wt_for = lambda _: stage
    pc.log = lambda _: None
    pc.ledger = lambda **_: None
    pc.cfg_snapshot = dict
    pc.cfg_damage = lambda before, after: ([], [])
    pc.runner = lambda _: ("stub", "stub")
    pc.agent_cmd = lambda *args, **kwargs: [sys.executable, "-c", (
        "import os,pathlib; pathlib.Path(os.environ['TMPDIR'], 'probe').write_text('ok')")]
    pc.CFG.recover_runs = False
    real_which = shutil.which
    bwrap = real_which("bwrap")
    pc.shutil.which = lambda name: (bwrap or "/usr/bin/bwrap") if name == "bwrap" else None
    original = pc.readonly_agent_command
    captured = []

    def capture(*args, **kwargs):
        command = original(*args, **kwargs)
        captured.append(command)
        return command

    pc.readonly_agent_command = capture
    profiles = [None, {"name": "locked", "backend": "bwrap", "permission_mode": "read-only", "home": "inherit", "env_allowlist": None}]
    for profile in profiles:
        with mock.patch.object(pc.config, "profile_for_stage", return_value=profile):
            result = pc.run_agent("addendum", "claude:opus", base / "brief", stage, output, 369)
        command = captured[-1]
        tmp = str(stage.with_name(stage.name + ".tmp"))
        readonly = next(i for i in range(len(command) - 2)
                        if command[i:i + 3] == ["--ro-bind", str(pc.WT_ROOT), str(pc.WT_ROOT)])
        assert any(command[i:i + 3] == ["--bind", tmp, tmp] for i in range(readonly + 3, len(command) - 2)), command
        if sys.platform.startswith("linux") and bwrap:
            assert result["rc"] == 0, (result, (output / "err.txt").read_text())
            assert (Path(tmp) / "probe").read_text() == "ok"
    print("issue 369 stage temp sandbox: PASS")
