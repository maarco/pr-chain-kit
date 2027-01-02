#!/usr/bin/env python3
"""Stage installs follow their lockfiles and never replace a live shared install."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("pc197", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)

with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    checkout = base / "checkout"
    frontend = checkout / "frontend"
    frontend.mkdir(parents=True)
    (frontend / "package.json").write_text('{}')
    (frontend / "package-lock.json").write_text('version one')
    pc.CHECKOUT = checkout
    pc.CFG = SimpleNamespace(ui_frontend_dir="frontend")
    pc.WORK = base / "work"
    pc.install_hook = lambda *args: None
    pc.log = lambda *args: None
    installs = []
    stage_lock = ["version one"]

    def fake_sh(*args, cwd=None, check=False, **kwargs):
        if args[0] == "git" and "add" in args:
            path = Path(args[-2])
            (path / "frontend").mkdir(parents=True)
            (path / "frontend/package-lock.json").write_text(stage_lock[0])
        if args[0] == "npm":
            installs.append(Path(cwd))
            modules = Path(cwd) / "node_modules"
            modules.mkdir(exist_ok=True)
            (modules / "vite").mkdir(exist_ok=True)
            (modules / ".package-lock.json").write_text('{}')  # npm ci always writes it
            (modules / "marker").write_text((Path(cwd) / "package-lock.json").read_text())
        return subprocess.CompletedProcess(args, 0, "", "")

    pc.sh = fake_sh
    first = base / "first"
    pc.make_wt(first, "HEAD")
    first_modules = first / "frontend/node_modules"
    assert first_modules.is_symlink(), "matching lockfile should share dependencies"
    assert (first_modules / "marker").read_text() == "version one"
    assert len(installs) == 1
    stage_lock[0] = "version two"
    different = base / "different"
    pc.make_wt(different, "HEAD")
    own = different / "frontend/node_modules"
    assert not own.is_symlink(), "different lockfile must install in the worktree"
    assert (own / "marker").read_text() == "version two"
    assert installs[-1] == different / "frontend"
    (frontend / "package-lock.json").write_text("version two")
    updated = base / "updated"
    pc.make_wt(updated, "HEAD")
    assert (updated / "frontend/node_modules").is_symlink()
    assert (updated / "frontend/node_modules/marker").read_text() == "version two"
    assert (first_modules / "marker").read_text() == "version one", "active stage must keep its original install"
    count = len(installs)
    again = base / "again"
    pc.make_wt(again, "HEAD")
    assert len(installs) == count, "unchanged checkout must not reinstall"

    race_checkout = base / "race-checkout"
    race_frontend = race_checkout / "frontend"
    race_frontend.mkdir(parents=True)
    old_manifest = {"name": "race-fixture", "version": "1.0.0"}
    old_lock = {"name": "race-fixture", "version": "1.0.0", "lockfileVersion": 3,
                "requires": True, "packages": {"": {"name": "race-fixture", "version": "1.0.0"}}}
    new_manifest = {**old_manifest, "dependencies": {"left-pad": "1.3.0"}}
    new_lock = {**old_lock, "packages": {
        "": {"name": "race-fixture", "version": "1.0.0", "dependencies": {"left-pad": "1.3.0"}},
        "node_modules/left-pad": {"version": "1.3.0"},
    }}
    (race_frontend / "package.json").write_text(json.dumps(old_manifest))
    (race_frontend / "package-lock.json").write_text(json.dumps(old_lock))
    pc.CHECKOUT = race_checkout
    pc.WORK = base / "race-work"

    def race_sh(*args, cwd=None, check=False, **kwargs):
        if args[0] == "git" and "add" in args:
            frontend = Path(args[-2]) / "frontend"
            frontend.mkdir(parents=True)
            (frontend / "package.json").write_text(json.dumps(old_manifest))
            (frontend / "package-lock.json").write_text(json.dumps(old_lock))
        if args[0] == "npm":
            manifest = json.loads((Path(cwd) / "package.json").read_text())
            lock = json.loads((Path(cwd) / "package-lock.json").read_text())
            manifest_deps = manifest.get("dependencies", {})
            lock_deps = lock["packages"][""].get("dependencies", {})
            if manifest_deps != lock_deps:
                raise RuntimeError("npm ci rejected mixed package snapshot")
            (Path(cwd) / "node_modules").mkdir()
        return subprocess.CompletedProcess(args, 0, "", "")

    pc.sh = race_sh
    real_copytree = shutil.copytree

    def update_at_snapshot(src, dst, *args, **kwargs):
        (race_frontend / "package.json").write_text(json.dumps(new_manifest))
        (race_frontend / "package-lock.json").write_text(json.dumps(new_lock))
        return real_copytree(src, dst, *args, **kwargs)

    pc.shutil.copytree = update_at_snapshot
    pc.make_wt(base / "race-stage", "HEAD")
    assert (base / "race-stage/frontend/node_modules").is_symlink(), "refresh race should keep a consistent shared install"
    pc.shutil.copytree = real_copytree
    print("worktree dependency lockfiles: ok")
