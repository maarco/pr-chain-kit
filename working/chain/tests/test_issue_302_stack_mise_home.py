"""A scratch HOME must not move mise: with the real config seen as an untrusted project file, every shim exits (#302).
The example stack script's own checks left the kit with that script; these cover the chain side."""
import importlib
import importlib.util
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
config = importlib.import_module("config")
runners = importlib.import_module("runners")


ORIG = {"PATH": "/usr/bin:/bin", "HOME": "/srv/home"}
WANT = {"MISE_GLOBAL_CONFIG_FILE": "/srv/home/.config/mise/config.toml",
        "MISE_CONFIG_DIR": "/srv/home/.config/mise",
        "MISE_DATA_DIR": "/srv/home/.local/share/mise",
        "MISE_STATE_DIR": "/srv/home/.local/state/mise",
        "MISE_CACHE_DIR": "/srv/home/.cache/mise"}


def mise(env):
    return {name: env.get(name) for name in WANT}


def test_per_stage_home_keeps_mise_on_the_original_home():
    with tempfile.TemporaryDirectory() as temp:
        config.configure({"repo": {"slug": "octo/widgets", "checkout": "/srv/w"}}, Path(temp))
        assert mise(config.stage_env(home="/scratch", environ=ORIG)) == WANT
        env = config.stage_env(environ=ORIG)
        assert env["HOME"] == ORIG["HOME"]
        assert mise(env) == WANT


def test_command_home_prefix_keeps_mise_on_the_original_home():
    env = config.stage_env(environ=ORIG)
    env["HOME"] = "/scratch/command-home"
    assert mise(env) == WANT


def test_remote_stages_do_not_get_this_machines_mise_folders():
    assert runners.stage_environment(dict(WANT, PATH="/bin")) == {"PATH": "/bin"}


if __name__ == "__main__":
    test_per_stage_home_keeps_mise_on_the_original_home()
    test_command_home_prefix_keeps_mise_on_the_original_home()
    test_remote_stages_do_not_get_this_machines_mise_folders()
    print("all issue 302 mise home checks passed")
