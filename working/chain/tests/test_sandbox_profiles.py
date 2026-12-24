"""Named sandbox profiles constrain stage-agent access and are recorded per run."""
import fixture_config
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "chain"))
import config

bwrap_probe_available = sys.platform.startswith("linux") and shutil.which("bwrap") is not None

tmp = pathlib.Path(tempfile.mkdtemp(prefix="sandbox-profiles--"))
writable_dir = tmp / "profile-output"
writable_dir.mkdir()
data = {
    "agent": {
        "sandbox_profiles": {
            "locked": {
                "writable": [str(writable_dir)],
                "network": False,
                "env_allowlist": ["PATH", "LANG"],
                "home": "per-stage",
                "permission_mode": "read-only",
            }
        },
        "stage_profiles": {"review": "locked"},
    }
}
data["paths"] = {"work": str(tmp / "data" / "work"), "worktree_root": str(tmp / "data" / "wt")}
os.environ["PR_CHAIN_CONFIG"] = fixture_config.make(data)
config.configure_standalone()
profile = config.profile_for_stage("review")
assert profile["name"] == "locked"
env = config.stage_env(environ={"PATH": "/bin", "LANG": "C", "SECRET": "private", "HOME": "/srv/home"},
                       profile=profile)
assert env == {"PATH": "/bin", "LANG": "C",
               "MISE_GLOBAL_CONFIG_FILE": "/srv/home/.config/mise/config.toml",
               "MISE_CONFIG_DIR": "/srv/home/.config/mise",
               "MISE_DATA_DIR": "/srv/home/.local/share/mise",
               "MISE_STATE_DIR": "/srv/home/.local/state/mise",
               "MISE_CACHE_DIR": "/srv/home/.cache/mise"}, env
home = config.make_stage_home(profile=profile)
assert home is not None and home.is_dir()
assert config.stage_env(home=home, profile=profile, environ={})["HOME"] == str(home)
config.remove_stage_home(home)

loader = importlib.machinery.SourceFileLoader("prchain_profiles", str(root / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain_profiles", loader))
loader.exec_module(pc)
wt = tmp / "worktree"
wt.mkdir()
subprocess.run(["git", "init", "-q", str(wt)], check=True)
subprocess.run(["git", "-C", str(wt), "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-q",
                "--allow-empty", "-m", "init"], check=True)
outdir = tmp / "output"
outdir.mkdir()
(outdir / "brief.md").write_text("review brief\n")
pc.CHECKOUT = tmp / "checkout"
pc.WT_ROOT = tmp / "worktrees"
pc.wt_for = lambda _: wt
pc._tracked_symlink_targets = lambda _: set()
pc.shutil.which = lambda name: "/usr/bin/bwrap" if name == "bwrap" else None
cmd = pc.readonly_agent_command("review", ["agent"], outdir, profile=profile)
assert "--unshare-net" in cmd, cmd
assert ["--ro-bind", "/", "/"] == cmd[cmd.index("--ro-bind"):cmd.index("--ro-bind") + 3], cmd
resolved_writable_dir = str(writable_dir.resolve())
assert ["--bind", resolved_writable_dir, resolved_writable_dir] == cmd[cmd.index("--bind"):cmd.index("--bind") + 3], cmd
if bwrap_probe_available:
    allowed = writable_dir / "allowed.txt"
    denied = tmp / "denied.txt"
    probe = "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('ok'); " \
            "exec(\"try: pathlib.Path(sys.argv[2]).write_text('bad')\\nexcept OSError: pass\")"
    result = subprocess.run([*cmd[:-1], sys.executable, "-c", probe, str(allowed), str(denied)],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert allowed.read_text() == "ok"
    assert not denied.exists(), "read-only profile must block writes outside its writable directories"
rw_cmd = pc.readonly_agent_command("fix", ["agent"], outdir,
                                   profile=dict(profile, permission_mode="read-write"))
assert ["--dev-bind", "/", "/"] == rw_cmd[1:4], rw_cmd

bad = dict(profile, backend="unavailable-container")
try:
    pc.readonly_agent_command("review", ["agent"], outdir, profile=bad)
except RuntimeError as exc:
    assert "cannot apply" in str(exc).lower(), exc
else:
    raise AssertionError("an unavailable profile backend must stop the stage")

inside_source = wt / "agent-output"
inside_source.mkdir()
try:
    pc.readonly_agent_command("review", ["agent"], outdir,
                              profile=dict(profile, writable=(str(inside_source),)))
except RuntimeError as exc:
    assert "overlaps read-only source" in str(exc), exc
else:
    raise AssertionError("a writable overlay must not bypass read-only reviewer sources")

records = []
pc.ledger = lambda **row: records.append(row)
pc.log = lambda _: None
pc.runner = lambda _: ("stub", "stub")
pc.agent_cmd = lambda *args, **kwargs: [sys.executable, "-c", "print('finished')"]
pc.stage_tmp_env = lambda cwd, env, fresh: env
pc.cfg_snapshot = dict
pc.cfg_damage = lambda before, after: ([], [])
pc.LIM["daily_token_cap"] = float("inf")
pc.shutil.which = lambda _: None
stopped = pc.run_agent("review", "test-model", outdir / "brief.md", wt, outdir, 75)
assert stopped["rc"] == 125 and "cannot apply" in stopped["sandbox_error"], stopped
assert records[-1]["sandbox_profile"] == "locked", records[-1]

pc.readonly_agent_command = lambda role, command, outdir, profile=None, home=None, **kwargs: command
result = pc.run_agent("review", "test-model", outdir / "brief.md", wt, outdir, 75)
assert result["rc"] == 0, result
assert records[-1]["sandbox_profile"] == "locked", records[-1]

print("all named sandbox profile checks passed")
