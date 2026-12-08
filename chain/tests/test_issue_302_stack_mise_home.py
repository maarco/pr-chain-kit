"""A scratch HOME must not move mise: with the real config seen as an untrusted project file, every shim exits (#302)."""
import importlib
import importlib.util
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
config = importlib.import_module("config")
runners = importlib.import_module("runners")

_spec = importlib.util.spec_from_file_location("ui_stack_302", ROOT / "examples/kollab/ui_stack.py")
ui_stack = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ui_stack)

ORIG = {"PATH": "/usr/bin:/bin", "HOME": "/srv/home"}
WANT = {"MISE_GLOBAL_CONFIG_FILE": "/srv/home/.config/mise/config.toml",
        "MISE_CONFIG_DIR": "/srv/home/.config/mise",
        "MISE_DATA_DIR": "/srv/home/.local/share/mise",
        "MISE_STATE_DIR": "/srv/home/.local/state/mise",
        "MISE_CACHE_DIR": "/srv/home/.cache/mise"}


def stack_env(parent):
    with tempfile.TemporaryDirectory() as temp:
        home = Path(temp) / "home"
        home.mkdir()
        with mock.patch.dict(os.environ, parent, clear=True):
            env = ui_stack.stack_env(home, temp)
        assert env["HOME"] == str(home)
        return env


def mise(env):
    return {name: env.get(name) for name in WANT}


def test_stack_env_points_mise_at_the_original_home():
    assert mise(stack_env(ORIG)) == WANT


def test_stack_env_keeps_set_mise_values():
    env = stack_env(dict(ORIG, MISE_DATA_DIR="/opt/mise-data"))
    assert mise(env) == dict(WANT, MISE_DATA_DIR="/opt/mise-data")


def test_stack_env_respects_xdg_folders():
    env = stack_env(dict(ORIG, XDG_CONFIG_HOME="/x/config", XDG_DATA_HOME="/x/data",
                         XDG_STATE_HOME="/x/state", XDG_CACHE_HOME="/x/cache"))
    assert mise(env) == {"MISE_GLOBAL_CONFIG_FILE": "/x/config/mise/config.toml", "MISE_CONFIG_DIR": "/x/config/mise",
                         "MISE_DATA_DIR": "/x/data/mise", "MISE_STATE_DIR": "/x/state/mise",
                         "MISE_CACHE_DIR": "/x/cache/mise"}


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
    test_stack_env_points_mise_at_the_original_home()
    test_stack_env_keeps_set_mise_values()
    test_stack_env_respects_xdg_folders()
    test_per_stage_home_keeps_mise_on_the_original_home()
    test_command_home_prefix_keeps_mise_on_the_original_home()
    test_remote_stages_do_not_get_this_machines_mise_folders()
    print("all issue 302 mise home checks passed")
