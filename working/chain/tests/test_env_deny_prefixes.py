"""Host-specific environment exclusions apply to inherited child variables."""
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config

parent = {"PATH": "/bin", "MYAPP_SECRET": "secret", "MYAPPROVED": "keep", "GH_TOKEN": "secret",
          "GITHUB_TOKEN": "secret", "KIT_TOKEN": "secret", "PR_CHAIN_TOKEN": "secret"}
with tempfile.TemporaryDirectory(prefix="env-prefix-") as tmp:
    config.configure({}, tmp)
    assert config.child_env(parent) == {"PATH": "/bin", "MYAPP_SECRET": "secret", "MYAPPROVED": "keep"}
    config.configure({"agent": {"env_deny_prefixes": ["MYAPP_"], "env_allowlist": list(parent)}}, tmp)
    assert config.child_env(parent) == {"PATH": "/bin", "MYAPPROVED": "keep"}
    staged = {k: v for k, v in config.stage_env(environ=parent).items() if not k.startswith("MISE_")}
    assert staged == {"PATH": "/bin", "MYAPPROVED": "keep"}, staged
    for invalid in ("MYAPP_", [""], [1], None):
        try:
            config.configure({"agent": {"env_deny_prefixes": invalid}}, tmp)
        except SystemExit:
            pass
        else:
            raise AssertionError(f"invalid prefixes accepted: {invalid!r}")
print("environment prefix checks passed")
