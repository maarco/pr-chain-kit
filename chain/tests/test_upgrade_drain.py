"""Tests for check-only staging, multi-loop drain coordination, breaking blocks, cancellation, and board restart."""
import fixture_config  # noqa: E402,I001
import io
import json
import os
import pathlib
import sys
import tarfile
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from pr_chain_kit import updates


def make_archive(version="0.2.0", *, manifest=None, config_py: str | None = None):
    files = {
        "pr_chain_kit/__init__.py": f'__version__ = "{version}"\n',
        "pr_chain_kit/cli.py": 'from pathlib import Path\nprint(Path(__file__).resolve().parent.parent)\n',
        "pr_chain_kit/updates.py": "# fixture\n",
        "pr-chain.toml": "[repo]\nslug = 'owner/name'\n",
        "bin/pr-chain": "#!/bin/sh\n",
        "bin/pr-chain-loop": "#!/bin/sh\n",
        "chain/budgets.py": (ROOT / "chain" / "budgets.py").read_text(encoding="utf-8"),
        "chain/board/config.html": "board fixture\n",
        "chain/board/wiki.html": "wiki fixture\n",
        "chain/board/spend.html": "spend fixture\n",
        "chain/board/prs.html": "prs fixture\n",
        "chain/board/issues.html": "issues fixture\n",
        "chain/board/actions.js": (ROOT / "chain/board/actions.js").read_text(encoding="utf-8"),
        "chain/board/cache.js": (ROOT / "chain/board/cache.js").read_text(encoding="utf-8"),
        "chain/board/runs.js": (ROOT / "chain/board/runs.js").read_text(encoding="utf-8"),
        "chain/board/repo.js": (ROOT / "chain/board/repo.js").read_text(encoding="utf-8"),
        "chain/board_actions.py": (ROOT / "chain/board_actions.py").read_text(encoding="utf-8"),
        "chain/config.py": config_py or """from pathlib import Path
class C:
 work=Path('/tmp'); models_file=Path('/dev/null'); board_config=''; checkout=Path('/tmp'); worktree_root=Path('/tmp'); slug=''
CFG=C(); CFG_PATH=Path('/dev/null'); CONFIGURED=True; PROMPTS_USER=Path('/tmp'); PROMPTS_BASE=Path('/tmp')
def ensure_standalone(): pass
def load_flow(): return {'limits': {'prs_at_once': {'value': 1}}}
def gh_bin(): return 'gh'
def prompt_names(): return []
def prompt_file(name): return Path('/tmp') / name
""",
        "chain/procs.py": (ROOT / "chain" / "procs.py").read_text(encoding="utf-8"),
        "chain/shared_activity.py": (ROOT / "chain" / "shared_activity.py").read_text(encoding="utf-8"),
        "chain/recovery.py": (ROOT / "chain" / "recovery.py").read_text(encoding="utf-8"),
        "bin/pr-chain-board": (ROOT / "bin" / "pr-chain-board").read_text(encoding="utf-8"),
        "chain/github.py": (ROOT / "chain" / "github.py").read_text(encoding="utf-8"),  # the board imports it (#353)
        "chain/gh_line.py": (ROOT / "chain" / "gh_line.py").read_text(encoding="utf-8"),  # github.py needs it (#731)
        **{f"chain/{name}": (ROOT / "chain" / name).read_text(encoding="utf-8") for name in (*updates.CONTROL_MODULES, "atomic.py")},
    }
    if manifest is not None:
        files["chain/migrations.json"] = json.dumps(manifest)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, value in files.items():
            data = value.encode("utf-8")
            info = tarfile.TarInfo(f"maarco-pr-chain-kit-fixture/{name}")
            info.size = len(data)
            info.mode = 0o755 if name.startswith("bin/") else 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def make_managed():
    base = pathlib.Path(tempfile.mkdtemp(prefix="pr-chain-drain-")).resolve()
    root = base / "managed"
    installed = updates.install(root, ROOT, ROOT / "pr_chain_kit")
    assert installed == "v0.1.0"
    cfg = base / "pr-chain.toml"
    cfg.write_text('[repo]\nslug = "org/app"\n\n[updates]\nenabled = false\n', encoding="utf-8")
    return base, root, cfg


def check_non_breaking_check_drain_and_activate():
    _, root, cfg = make_managed()
    original_latest = updates.latest_release
    try:
        updates.latest_release = lambda: ("v0.2.0", make_archive("0.2.0", manifest={
            "schema_version": 1,
            "releases": [{"version": "0.2.0", "breaking": False, "summary": "New check mode", "notes": ["Board banner"], "changes": []}],
        }))
        # Check-only stages v0.2.0 without moving current.
        res = updates.check(root, config_path=cfg)
        assert res["status"] == "available" and res["breaking"] is False, res
        assert res["staged_version"] == "v0.2.0", res
        assert (root / "current").resolve().name == "v0.1.0"
        assert (root / "releases" / "v0.2.0").is_dir()

        # Register two live loops (current PID + synthetic dead PID that must be pruned).
        updates.register_loop(
            root, pid=os.getpid(), slug="org/app", release="v0.1.0", active_chains=2,
            draining=False, pr=[123, 456],
        )
        updates.register_loop(root, pid=999999, slug="org/dead", release="v0.1.0", active_chains=5, draining=False)
        loops = updates.active_loops(root)
        assert len(loops) == 1 and loops[0]["slug"] == "org/app" and loops[0]["active_chains"] == 2, loops
        assert loops[0]["pr"] == [123, 456], loops
        assert updates.total_active_chains(root) == 2

        # Request upgrade enters draining; activation MUST wait while active_chains > 0.
        req = updates.request_upgrade(root, "v0.2.0", requested_by="board", config_path=cfg)
        assert req["status"] == "draining" and updates.is_draining(root)["target_version"] == "v0.2.0", req
        mid = updates.complete_upgrade_if_drained(root, config_path=cfg)
        assert mid["state"] == "draining" and mid["active_chains"] == 2, mid
        assert (root / "current").resolve().name == "v0.1.0", "must not activate before drain finishes"

        # Cancel drain works cleanly before activation.
        cancelled = updates.cancel_upgrade(root)
        assert cancelled["status"] == "available" and updates.is_draining(root) is None, cancelled

        # Re-request drain, drain active_chains to 0, then complete activates and preserves config intact.
        updates.request_upgrade(root, "v0.2.0", requested_by="auto", config_path=cfg)
        updates.register_loop(root, pid=os.getpid(), slug="org/app", release="v0.1.0", active_chains=0, draining=True)
        done = updates.complete_upgrade_if_drained(root, config_path=cfg)
        assert done["state"] == "done" and done["installed_version"] == "v0.2.0", done
        assert (root / "current").resolve().name == "v0.2.0"
        assert updates.is_draining(root) is None
        assert updates.board_restart_target(root, root / "releases" / "v0.1.0") == (root / "releases" / "v0.2.0").resolve()
        assert updates.board_restart_target(root, root / "releases" / "v0.2.0") is None
        assert cfg.read_text(encoding="utf-8") == '[repo]\nslug = "org/app"\n\n[updates]\nenabled = false\n'
        updates.unregister_loop(root, os.getpid())
        assert updates.active_loops(root) == []
    finally:
        updates.latest_release = original_latest


def check_breaking_release_blocks_auto_and_direct_upgrade_until_migrated():
    _, root, cfg = make_managed()
    original_latest = updates.latest_release
    try:
        breaking_manifest = {
            "schema_version": 1,
            "releases": [
                {
                    "version": "0.3.0",
                    "breaking": True,
                    "summary": "Breaking setting",
                    "changes": [
                        {
                            "id": "land-mode",
                            "kind": "required",
                            "breaking": True,
                            "title": "Choose land mode",
                            "description": "Set [land] mode.",
                            "key": "land.mode",
                            "type": "select",
                            "options": ["pr", "batch"],
                            "default": "pr",
                            "required": True,
                        }
                    ],
                }
            ],
        }
        updates.latest_release = lambda: ("v0.3.0", make_archive("0.3.0", manifest=breaking_manifest))

        # Even update(activate=True) MUST block a breaking release and leave current on v0.1.0.
        res = updates.update(root, activate=True, config_path=cfg)
        assert res["status"] == "needs-migration" and res["breaking"] is True, res
        assert (root / "current").resolve().name == "v0.1.0", "breaking release must never auto-activate"

        # Direct request_upgrade without config_migrated=True MUST refuse.
        try:
            updates.request_upgrade(root, "v0.3.0", requested_by="board", config_path=cfg)
        except ValueError as exc:
            assert "breaking" in str(exc).lower() or "migration" in str(exc).lower(), exc
        else:
            raise AssertionError("request_upgrade must refuse an unmigrated breaking release")

        # After migrating config (config_migrated=True), drain and completion succeed.
        updates.request_upgrade(root, "v0.3.0", requested_by="board", config_path=cfg, config_migrated=True)
        done = updates.complete_upgrade_if_drained(root, config_path=cfg)
        assert done["state"] == "done" and (root / "current").resolve().name == "v0.3.0", done
    finally:
        updates.latest_release = original_latest


def check_config_check_interval():
    sys.path.insert(0, str(ROOT / "chain"))
    import config
    assert config.Cfg().updates_check_interval_hours == 6

    def set_updates(updates):
        settings = json.loads(pathlib.Path(fixture_config.__file__).with_name("test-settings.json").read_text(encoding="utf-8"))
        settings["updates"] = updates
        os.environ["PR_CHAIN_CONFIG"] = fixture_config.make(settings)
        config.configure_standalone()

    set_updates({"enabled": False, "check_interval_hours": 2})
    assert config.updates_check_interval_seconds() == 2 * 3600
    set_updates({"check_interval_hours": -1})
    assert config.updates_check_interval_seconds() == 6 * 3600
    for value in ("1e308", "inf", "0", "-1"):
        set_updates({"check_interval_hours": float(value)})
        assert config.updates_check_interval_seconds() == 6 * 3600, value
    set_updates({"check_interval_hours": 0.001})
    assert config.updates_check_interval_seconds() == 60
    set_updates({})
    assert config.updates_check_interval_seconds() == 6 * 3600


def check_drain_waits_only_for_the_requesting_repo():
    _, root, cfg = make_managed()
    original_latest = updates.latest_release
    original_alive = updates._pid_alive
    original_identity = updates._process_identity
    try:
        updates.latest_release = lambda: ("v0.2.0", make_archive("0.2.0", manifest={
            "schema_version": 1,
            "releases": [{"version": "0.2.0", "breaking": False, "summary": "New check mode", "notes": [], "changes": []}],
        }))
        updates.check(root, config_path=cfg)
        updates._pid_alive = lambda pid: pid in (81001, 81002)
        updates._process_identity = lambda pid: f"test:{pid}"
        updates.register_loop(root, pid=81001, slug="org/long", release="v0.1.0", active_chains=1)
        updates.register_loop(root, pid=81002, slug="org/app", release="v0.1.0", active_chains=0)

        req = updates.request_upgrade(root, "v0.2.0", requested_by="board", config_path=cfg)
        assert req["active_chains"] == 0, req
        assert updates.is_draining(root, repo_slug="org/long") is None
        assert updates.is_draining(root, repo_slug="org/app")["repo_slug"] == "org/app"
        done = updates.complete_upgrade_if_drained(root, config_path=cfg)
        assert done["state"] == "done" and done["installed_version"] == "v0.2.0", done
        assert updates.total_active_chains(root) == 1
    finally:
        updates.latest_release = original_latest
        updates._pid_alive = original_alive
        updates._process_identity = original_identity


def check_second_repo_cannot_take_over_a_drain():
    _, root, cfg = make_managed()
    original_latest = updates.latest_release
    original_alive = updates._pid_alive
    original_identity = updates._process_identity
    try:
        updates.latest_release = lambda: ("v0.2.0", make_archive("0.2.0", manifest={
            "schema_version": 1,
            "releases": [{"version": "0.2.0", "breaking": False, "summary": "New check mode", "notes": [], "changes": []}],
        }))
        updates.check(root, config_path=cfg)
        updates._pid_alive = lambda pid: pid in (81001, 81002)
        updates._process_identity = lambda pid: f"test:{pid}"
        updates.register_loop(root, pid=81001, slug="org/app", release="v0.1.0", active_chains=1)
        updates.register_loop(root, pid=81002, slug="org/other", release="v0.1.0", active_chains=0)

        updates.request_upgrade(root, "v0.2.0", requested_by="board", config_path=cfg, repo_slug="org/app")
        updates.request_upgrade(root, "v0.2.0", requested_by="auto", config_path=cfg, repo_slug="org/other")
        waiting = updates.complete_upgrade_if_drained(root, config_path=cfg, repo_slug="org/app")

        assert waiting == {"state": "draining", "active_chains": 1, "target_version": "v0.2.0"}, waiting
    finally:
        updates.latest_release = original_latest
        updates._pid_alive = original_alive
        updates._process_identity = original_identity


def main():
    check_config_check_interval()
    check_non_breaking_check_drain_and_activate()
    check_breaking_release_blocks_auto_and_direct_upgrade_until_migrated()
    check_drain_waits_only_for_the_requesting_repo()
    check_second_repo_cannot_take_over_a_drain()
    print("upgrade drain: check-only/multi-loop drain/cancel/breaking-block/activate/board-restart: ok")


if __name__ == "__main__":
    main()
