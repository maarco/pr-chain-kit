"""Keep mise on the real user's setup for a child process that gets a scratch HOME."""
from pathlib import Path


def keep_mise_home(env, original):
    """Set MISE_* in env from the original environment (the one before HOME changed). A value already set is kept.
    Without this mise reads the real config.toml as an untrusted project file and every shim exits (#302)."""
    home = Path(original.get("HOME") or Path.home())

    def folder(name, xdg, default):
        return original.get(name) or str(Path(original.get(xdg) or home / default) / "mise")

    config_dir = folder("MISE_CONFIG_DIR", "XDG_CONFIG_HOME", ".config")
    values = {
        "MISE_GLOBAL_CONFIG_FILE": original.get("MISE_GLOBAL_CONFIG_FILE") or str(Path(config_dir) / "config.toml"),
        "MISE_CONFIG_DIR": config_dir,
        "MISE_DATA_DIR": folder("MISE_DATA_DIR", "XDG_DATA_HOME", ".local/share"),
        "MISE_STATE_DIR": folder("MISE_STATE_DIR", "XDG_STATE_HOME", ".local/state"),
        "MISE_CACHE_DIR": folder("MISE_CACHE_DIR", "XDG_CACHE_HOME", ".cache"),
    }
    for name, value in values.items():
        env.setdefault(name, value)
