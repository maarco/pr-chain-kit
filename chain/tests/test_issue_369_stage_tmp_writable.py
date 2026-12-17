"""A read-only stage can write its own temp folder, and still nothing else under the worktree root."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import math
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

source = pathlib.Path(__file__).resolve().parents[2] / "bin/pr-chain"
PROBE = (
    "import os, pathlib, sys\n"
    "pathlib.Path(os.environ['TMPDIR'], 'probe').write_text('ok')\n"
    "try:\n"
    " pathlib.Path(sys.argv[1]).write_text('bad')\n"
    "except OSError:\n"
    " pass\n"
)


def make_repo(path):
    path.mkdir(parents=True)
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True, capture_output=True)
    (path / "tracked.txt").write_text("source\n")
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "-c", "user.name=test", "-c", "user.email=test@local",
                    "commit", "-qm", "fixture"], check=True, capture_output=True)


def launch(tmp, execute=False):
    """Start a read-only addendum stage and return what its runner was handed."""
    env = {"KIT_WORK": str(tmp / "work"), "PR_CHAIN_WT_ROOT": str(tmp / "wt-root"),
           "PR_CHAIN_CONFIG": fixture_config.path()}
    with mock.patch.dict(os.environ, env), mock.patch.object(sys, "dont_write_bytecode", True):
        loader = importlib.machinery.SourceFileLoader("prchain_stage_tmp", str(source))
        pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_stage_tmp", loader))
        loader.exec_module(pc)
    pc.WORK, pc.WT_ROOT, pc.CHECKOUT = tmp / "work", tmp / "wt-root", tmp / "checkout"
    make_repo(pc.CHECKOUT)
    outdir = pc.WORK / "prs" / "1" / "r1-addendum"
    stage_wt = pc.wt_for(outdir)
    make_repo(stage_wt)
    outdir.mkdir(parents=True)
    (outdir / "brief.md").write_text("Fixture brief for the stage temp folder check.\n")  # the worker copies the brief from outdir
    seen = {"wt_root": pc.WT_ROOT, "stage_wt": stage_wt}

    class Runner:
        def run(self, command, workspace, env, timeout, stdout=None, stderr=None):
            seen.update(command=list(command), tmpdir=env["TMPDIR"])
            if not execute:
                return 0
            return subprocess.run(command, cwd=workspace, env=env, stdout=stdout, stderr=stderr, check=False).returncode

    pc.stage_runner = Runner
    pc.agent_cmd = lambda model, prompt, brief: [sys.executable, "-c", PROBE, str(stage_wt / "blocked.txt")]
    pc.log = lambda _: None
    pc.ledger = lambda **row: None
    pc.cfg_snapshot = dict
    pc.cfg_damage = lambda before, after: ([], [])
    real_which = shutil.which
    fake = {"bwrap": real_which("bwrap") or "/usr/bin/bwrap", "sandbox-exec": None}
    with mock.patch.object(shutil, "which", lambda name, *a, **k: fake[name] if name in fake else real_which(name, *a, **k)), \
            mock.patch.dict(pc.LIM, {"daily_token_cap": math.inf}):
        seen["result"] = pc.run_agent("addendum", "test-model", outdir / "brief.md", stage_wt, outdir, 1)
    return seen


def test_stage_tmp_is_bound_writable_after_the_read_only_root():
    if not sys.platform.startswith("linux"):  # shared workers run only on Linux (shared_worker.py:541)
        return
    with tempfile.TemporaryDirectory(prefix="pr-chain-stage-tmp-") as raw:
        seen = launch(pathlib.Path(raw).resolve())
        assert seen["result"]["rc"] == 0, seen["result"]
        command, tmpdir = seen["command"], seen["tmpdir"]
        stage_wt, wt_root = seen["stage_wt"], seen["wt_root"]
        assert tmpdir == str(wt_root / (stage_wt.name + ".tmp")), tmpdir
        sandbox = command[:command.index("--")]
        binds = [(i, kind, target) for i, (kind, target) in enumerate(zip(sandbox, sandbox[2:]))
                 if kind in ("--bind", "--ro-bind", "--dev-bind")]
        read_only_root = [i for i, kind, target in binds if kind == "--ro-bind" and target == str(wt_root)]
        writable_tmp = [i for i, kind, target in binds if kind == "--bind" and target == tmpdir]
        assert read_only_root, sandbox
        assert writable_tmp, f"stage temp folder is not bound writable: {sandbox}"
        assert sandbox[writable_tmp[0]:writable_tmp[0] + 3] == ["--bind", tmpdir, tmpdir], sandbox
        assert writable_tmp[0] > read_only_root[0], sandbox
        # "/" is the host as it is; everything bound writable on top of the read-only root is the temp folder.
        assert [target for _, kind, target in binds if kind != "--ro-bind" and target != "/"] == [tmpdir], sandbox


def test_agent_writes_its_tmpdir_but_not_the_worktree():
    if not (sys.platform.startswith("linux") and shutil.which("bwrap")):
        return
    with tempfile.TemporaryDirectory(prefix="pr-chain-stage-tmp-") as raw:
        seen = launch(pathlib.Path(raw).resolve(), execute=True)
        assert seen["result"]["rc"] == 0, seen["result"]
        assert pathlib.Path(seen["tmpdir"], "probe").read_text() == "ok"
        assert not (seen["stage_wt"] / "blocked.txt").exists()


if __name__ == "__main__":
    test_stage_tmp_is_bound_writable_after_the_read_only_root()
    test_agent_writes_its_tmpdir_but_not_the_worktree()
    print("issue 369 stage temp folder checks passed")
