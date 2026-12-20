"""Agent allowlists must be lists of environment variable names."""
import pathlib
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config  # noqa: E402


def load(agent):
    config.CFG.load({"agent": agent}, env={}, near=pathlib.Path("/tmp"),
                    fallback=pathlib.Path("/tmp"), folder=pathlib.Path("/tmp"))


for invalid in ("PATH", 42, {"PATH": True}, ["PATH", 1]):
    try:
        load({"env_allowlist": invalid})
    except SystemExit as exc:
        assert "[agent].env_allowlist must be a list of names" in str(exc), exc
    else:
        raise AssertionError(f"invalid env_allowlist accepted: {invalid!r}")

load({"env_allowlist": ["PATH", "LANG"]})
staged = config.stage_env(environ={"PATH": "/usr/bin", "LANG": "C", "OTHER": "x"})
assert staged["PATH"] == "/usr/bin" and staged["LANG"] == "C" and "OTHER" not in staged
load({"env_allowlist": []})
assert "PATH" not in config.stage_env(environ={"PATH": "/usr/bin"})
load({})
assert config.stage_env(environ={"PATH": "/usr/bin"})["PATH"] == "/usr/bin"
print("agent env allowlist validation: ok")
