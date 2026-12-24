"""A shared frontend install marked complete is reused only while its node_modules still holds an npm install."""
import fixture_config  # noqa: E402,I001
import atexit
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

root = pathlib.Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
scratch = pathlib.Path(tempfile.mkdtemp(prefix="issue-292--prc")).resolve()
atexit.register(shutil.rmtree, scratch, True)
os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(scratch / "work"),
                  PR_CHAIN_WT_ROOT=str(scratch / "wt"))
sys.path.insert(0, str(root / "chain"))
loader = importlib.machinery.SourceFileLoader("prchain", str(root / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader))
loader.exec_module(pc)


def write_frontend(checkout):
    frontend = checkout / pc.CFG.ui_frontend_dir
    frontend.mkdir(parents=True)
    (frontend / "package-lock.json").write_text('{"lockfileVersion": 3}\n')


def check_reuse(case, leftovers, installs_expected):
    """Make one stage, leave `leftovers` as the whole shared node_modules, then make a second stage."""
    base = scratch / case
    write_frontend(base / "checkout")
    installs = []

    def fake_sh(*args, cwd=None, **kwargs):
        if args[0] == "npm":
            installs.append(cwd)
            (cwd / "node_modules").mkdir()
            (cwd / "node_modules/.package-lock.json").write_text("{}\n")
            (cwd / "node_modules/vite").mkdir()
            (cwd / "node_modules/vite/package.json").write_text('{"name":"vite"}\n')
        elif args[:3] == ("node", "-e", "require.resolve('vite')"):
            return subprocess.CompletedProcess(args, 0 if (cwd / "node_modules/vite/package.json").is_file() else 1,
                                               "", "")
        elif "add" in args:  # git worktree add -q --detach <path> <ref>
            write_frontend(pathlib.Path(args[-2]))
        return subprocess.CompletedProcess(args, 0, "", "")

    with mock.patch.object(pc, "sh", fake_sh), mock.patch.object(pc, "install_hook"), \
         mock.patch.object(pc, "CHECKOUT", base / "checkout"), mock.patch.object(pc, "WORK", base / "work"):
        pc.make_wt(base / "stage-1", "HEAD")
        shared = (base / "stage-1" / pc.CFG.ui_frontend_dir / "node_modules").resolve()
        assert len(installs) == 1, installs
        shutil.rmtree(shared)
        shared.mkdir()
        for name in leftovers:
            (shared / name).parent.mkdir(parents=True, exist_ok=True)
            (shared / name).write_text("{}\n")
        assert (shared.parents[len(pathlib.Path(pc.CFG.ui_frontend_dir).parts) + 1] / ".complete").is_file()
        pc.make_wt(base / "stage-2", "HEAD")

    linked = base / "stage-2" / pc.CFG.ui_frontend_dir / "node_modules"
    assert linked.is_symlink() and linked.resolve() == shared, linked
    assert len(installs) == installs_expected, f"{case}: {len(installs)} installs, expected {installs_expected}"
    assert (linked / ".package-lock.json").is_file(), f"{case}: stage linked to an unusable install"


def test_empty_shared_install_is_rebuilt():
    check_reuse("empty", [], installs_expected=2)


def test_shared_install_with_only_vite_temp_is_rebuilt():
    check_reuse("vite-temp", [".vite-temp/build.mjs"], installs_expected=2)


def test_partial_shared_install_is_rebuilt():
    check_reuse("partial", [".package-lock.json"], installs_expected=2)


def test_usable_shared_install_is_reused():
    check_reuse("usable", [".package-lock.json", "vite/package.json"], installs_expected=1)


if __name__ == "__main__":
    test_empty_shared_install_is_rebuilt()
    test_shared_install_with_only_vite_temp_is_rebuilt()
    test_partial_shared_install_is_rebuilt()
    test_usable_shared_install_is_reused()
