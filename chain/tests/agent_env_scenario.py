"""Stage-agent environment. Default: parent env minus KIT_/PR_CHAIN_/GH_/GITHUB_, then [agent] env and mise paths
from the original HOME. [agent] env_allowlist = [...]: the child gets only those names plus [agent] env and mise paths,
the GH_/GITHUB_ strip still applies, and token-looking values are dropped whatever the name.
[agent] home = "per-stage": every stage agent gets a fresh HOME under the work folder, created and removed by the kit."""
import fixture_config  # noqa: I001
import atexit
import importlib.machinery
import importlib.util
import logging
import os
import pathlib
import shutil
import stat
import sys
import tempfile
from unittest import mock

sys.dont_write_bytecode = True
root = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "chain"))
tmp = pathlib.Path(tempfile.mkdtemp(prefix="agent-env--prc")).resolve()
atexit.register(shutil.rmtree, tmp, True)
config = importlib.import_module("config")

PARENT = {"PATH": "/usr/bin:/bin", "HOME": "/srv/home", "LANG": "C", "TERM": "xterm", "EDITOR": "vi",
          "GH_TOKEN": "plain", "GITHUB_TOKEN": "plain", "KIT_REPO": "x", "MYAPP_X": "x",
          "MY_KEY": "ghp_aaaa", "OTHER": "github_pat_bbbb", "A": "gho_c", "B": "ghs_d", "C": "ghu_e", "KEEP": "notatoken"}
MISE = {"MISE_GLOBAL_CONFIG_FILE": "/srv/home/.config/mise/config.toml",
        "MISE_CONFIG_DIR": "/srv/home/.config/mise",
        "MISE_DATA_DIR": "/srv/home/.local/share/mise",
        "MISE_STATE_DIR": "/srv/home/.local/state/mise",
        "MISE_CACHE_DIR": "/srv/home/.cache/mise"}


def host(**agent):
    settings = {"repo": {"slug": "octo/widgets", "checkout": "/srv/w"}, "agent": agent,
                "paths": {"work": str(tmp / "data" / "work"), "worktree_root": str(tmp / "data" / "wt")}}
    os.environ["PR_CHAIN_CONFIG"] = fixture_config.make(settings)
    config.configure_standalone()
    return config.CFG


# 1. default: parent env plus derived mise paths. No allowlist, so an odd-named token value is NOT filtered here (opt-in only).
host(env={"MYAPP_NO_KEYRING": "1"})
env = config.stage_env(environ=PARENT)
assert env == dict(config.child_env(PARENT), MYAPP_NO_KEYRING="1", **MISE), env
assert env["MY_KEY"] == "ghp_aaaa" and "GH_TOKEN" not in env

# 2. allowlist: only those names + [agent] env and derived mise paths; strip still applies; token-looking values go whatever the name
host(env_allowlist=["PATH", "LANG", "GH_TOKEN", "MY_KEY", "OTHER", "A", "B", "C", "KEEP", "NOPE"],
     env={"AGENT_VAR": "1", "BAD": "github_pat_zzz", "FINE": "ok"})
env = config.stage_env(environ=PARENT)
assert env == {"PATH": "/usr/bin:/bin", "LANG": "C", "KEEP": "notatoken", "AGENT_VAR": "1", "FINE": "ok", **MISE}, env

# 2b. an empty allowlist is still opt-in: only [agent] env and derived mise paths
host(env_allowlist=[], env={"ONLY": "me"})
assert config.stage_env(environ=PARENT) == {"ONLY": "me", **MISE}

# 2c. extra (per-call values such as GH_CONFIG_DIR) are added and survive the allowlist strip
host(env_allowlist=["PATH"])
env = config.stage_env(extra={"GH_CONFIG_DIR": "/x/no-gh", "GIT_TERMINAL_PROMPT": "0"}, environ=PARENT)
assert env == {"PATH": "/usr/bin:/bin", "GH_CONFIG_DIR": "/x/no-gh", "GIT_TERMINAL_PROMPT": "0", **MISE}, env

# 3. per-stage HOME: fresh, distinct, under the work folder, created and removed by the kit
cfg = host(home="per-stage")
a, b = config.make_stage_home(), config.make_stage_home()
assert a != b and a.is_dir() and b.is_dir()
assert cfg.work in a.parents, (a, cfg.work)
(a / "marker").write_text("x")
assert config.stage_env(home=a, environ=PARENT)["HOME"] == str(a)
restricted = a / "restricted"
restricted.mkdir()
(restricted / "marker").write_text("x")
restricted.chmod(0o500)
try:
    config.remove_stage_home(a)
    assert not a.exists(), "remove_stage_home leaves a stage HOME with a non-writable nested directory"
finally:
    if a.exists():
        restricted.chmod(0o700)
        shutil.rmtree(a)
stuck = pathlib.Path(tempfile.mkdtemp(prefix="stage-home--", dir=tmp))
errors = []
logger = logging.getLogger(config.__name__)
handler = logging.Handler()
handler.emit = lambda record: errors.append(record.getMessage())
logger.addHandler(handler)
try:
    with mock.patch.object(config.shutil, "rmtree", side_effect=PermissionError("persistent cleanup failure")):
        config.remove_stage_home(stuck)
finally:
    logger.removeHandler(handler)
assert stuck.exists(), "a failed retry must not raise or claim that the stage HOME was removed"
assert any("persistent cleanup failure" in message for message in errors), errors
shutil.rmtree(stuck)
outside = pathlib.Path(tempfile.mkdtemp(prefix="outside--", dir=tmp))
locked = outside / "locked"
locked.mkdir()
locked.chmod(0o500)
link = pathlib.Path(tmp) / "stage-home-link"
link.symlink_to(outside, target_is_directory=True)
config.remove_stage_home(link)
assert stat.S_IMODE(locked.stat().st_mode) == 0o500, "cleanup must not chmod outside a symlinked stage HOME"
assert locked.exists() and not os.path.lexists(link), "remove the link itself, never what it points to"
# Race: the root is swapped for a symlink after the link check, while the first rmtree fails.
race = pathlib.Path(tempfile.mkdtemp(prefix="stage-home-race--", dir=tmp))
real_rmtree = shutil.rmtree
calls = []


def swap_root_then_fail(path, *args, **kwargs):
    calls.append(path)
    if len(calls) == 1:
        race.rename(race.with_name(race.name + "-moved"))
        race.symlink_to(outside, target_is_directory=True)
        raise PermissionError("injected race")
    return real_rmtree(path, *args, **kwargs)


with mock.patch.object(config.shutil, "rmtree", side_effect=swap_root_then_fail):
    config.remove_stage_home(race)
assert stat.S_IMODE(locked.stat().st_mode) == 0o500, "a root swapped for a symlink mid-cleanup must not be followed"
os.unlink(race)
shutil.rmtree(race.with_name(race.name + "-moved"))
locked.chmod(0o700)
shutil.rmtree(outside)
config.remove_stage_home(b)
config.remove_stage_home(None)  # no-op
assert not a.exists() and not b.exists()
host()
assert config.make_stage_home() is None, "unset: no per-stage home"
assert config.stage_env(environ=PARENT)["HOME"] == "/srv/home"

# 4. run_agent uses all of it: the shared-worker launch gets the stage env and HOME (a stub stands in for the launch)
env_os = {k: v for k, v in os.environ.items() if not k.startswith(("KIT_", "PR_CHAIN_", "GH_", "GITHUB_"))}
os.environ.clear()
os.environ.update(env_os)
os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(tmp / "work"),
                  PR_CHAIN_WT_ROOT=str(tmp / "wt"), STRAY_SECRET="ghp_leak", LANG="C")
loader = importlib.machinery.SourceFileLoader("prchain", str(root / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader))
loader.exec_module(pc)
seen = {}
pc.runner = lambda m: ("stub", "stub")
pc.CFG.agent_env = {"FROM_CFG": "1"}


def launch(role, model, brief, cwd, outdir, pr, home, profile, env, prompt, **options):
    seen["env"] = dict(env)
    return {"rc": 0, "secs": 0, "turns": None, "cost": None}


pc._run_shared_agent = launch


def run():
    d = tmp / "out"
    r = pc.run_agent("fix", None, tmp / "brief.md", tmp, d, 1)
    assert r["rc"] == 0, r
    env = seen["env"]
    return f"HOME={env.get('HOME', '')}\n" + "".join(f"{k}={v}\n" for k, v in env.items())


out = run()  # default: the stray token variable passes (unchanged behaviour), HOME is the parent's
assert "STRAY_SECRET=ghp_leak" in out and f"HOME={os.environ.get('HOME', '')}\n" in out, out
pc.CFG.env_allowlist = ["PATH", "STRAY_SECRET"]
pc.CFG.agent_home = "per-stage"
out = run()
assert "STRAY_SECRET" not in out and "FROM_CFG=1" in out, out
home = out.splitlines()[0][len("HOME="):]
assert home and home != os.environ.get("HOME") and str(pc.CFG.work) in home, home
assert not pathlib.Path(home).exists(), "the kit removes the per-stage HOME after the run"
print("PASS")
