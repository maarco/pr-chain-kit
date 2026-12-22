"""Host-specific environment exclusions apply to inherited child variables."""
import fixture_config  # noqa: E402,I001
import json
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config


def configure_agent(agent, data_dir):
    """Configure from the stock test settings with this [agent] section, and every folder under data_dir."""
    settings = json.loads(pathlib.Path(__file__).with_name("test-settings.json").read_text(encoding="utf-8"))
    settings["agent"] = agent
    data = pathlib.Path(data_dir)
    settings["paths"] = {"work": str(data / "work"), "worktree_root": str(data / "wt")}
    os.environ["PR_CHAIN_CONFIG"] = fixture_config.make(settings)
    config.configure_standalone()


parent = {"PATH": "/bin", "MYAPP_SECRET": "secret", "MYAPPROVED": "keep", "GH_TOKEN": "secret",
          "GITHUB_TOKEN": "secret", "KIT_TOKEN": "secret", "PR_CHAIN_TOKEN": "secret"}
with tempfile.TemporaryDirectory(prefix="env-prefix-") as tmp:
    configure_agent({}, tmp)
    assert config.child_env(parent) == {"PATH": "/bin", "MYAPP_SECRET": "secret", "MYAPPROVED": "keep"}
    configure_agent({"env_deny_prefixes": ["MYAPP_"], "env_allowlist": list(parent)}, tmp)
    assert config.child_env(parent) == {"PATH": "/bin", "MYAPPROVED": "keep"}
    staged = {k: v for k, v in config.stage_env(environ=parent).items() if not k.startswith("MISE_")}
    assert staged == {"PATH": "/bin", "MYAPPROVED": "keep"}, staged
    for invalid in ("MYAPP_", [""], [1], None):
        try:
            configure_agent({"env_deny_prefixes": invalid}, tmp)
        except SystemExit:
            pass
        else:
            raise AssertionError(f"invalid prefixes accepted: {invalid!r}")
print("environment prefix checks passed")
