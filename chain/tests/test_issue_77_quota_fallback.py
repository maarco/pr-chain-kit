"""Quota-only provider fallback uses fake agent outcomes and records the selected provider."""
import fixture_config  # noqa: E402,I001
import atexit
import importlib.machinery
import importlib.util
import json
import math
import os
import pathlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="fallback--prc"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("prchain77", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain77", loader))
loader.exec_module(pc)
pc.PROVIDERS_FILE.write_text(json.dumps({
    "primary": {"command": "cmd:primary", "fallbacks": ["backup"]},
    "backup": {"command": "cmd:backup", "fallbacks": []},
}))
models = json.loads(pc.COMMANDS_FILE.read_text())  # the commands are the "commands" section of models.json
models["commands"] = {
    "primary": "fake-primary <brief.md>",
    "backup": "fake-backup <brief.md>",
}
pc.COMMANDS_FILE.write_text(json.dumps(models))
home = TMP / "stage-home"
home.mkdir()
pc.config.make_stage_home = lambda: home
pc.config.remove_stage_home = lambda _path: None
pc.LIM["daily_token_cap"] = math.inf
calls = []


def fake_attempt(role, model, brief, cwd, outdir, pr, _home):
    calls.append(getattr(model, "name", ""))
    outdir.mkdir(parents=True, exist_ok=True)
    if len(calls) == 1:
        (outdir / "err.txt").write_text("provider quota exceeded")
        return {"rc": 1, "provider": "primary"}
    return {"rc": 0, "provider": "backup"}


pc._run_agent = fake_attempt
result = pc.run_agent("review", pc.resolve_cmd("cmd:primary"), "brief", TMP, TMP / "run", 17)
assert calls == ["primary", "backup"], calls
assert result["rc"] == 0 and result["provider"] == "backup", result

calls.clear()
pc.MODEL_LIMITS.write_text("{}")


def ordinary_failure(role, model, brief, cwd, outdir, pr, _home):
    calls.append(getattr(model, "name", ""))
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "err.txt").write_text("invalid configuration")
    return {"rc": 1, "provider": "primary"}


pc._run_agent = ordinary_failure
result = pc.run_agent("review", pc.resolve_cmd("cmd:primary"), "brief", TMP, TMP / "other-run", 18)
assert calls == ["primary"], calls
assert result["rc"] == 1

calls.clear()
pc.MODEL_LIMITS.write_text("{}")


def http_429(role, model, brief, cwd, outdir, pr, _home):
    selected = getattr(model, "name", "")
    calls.append(selected)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "err.txt").write_text("HTTP 429 Too Many Requests")
    return {"rc": 0 if selected == "backup" else 1, "provider": selected}


pc._run_agent = http_429
result = pc.run_agent("review", pc.resolve_cmd("cmd:primary"), "brief", TMP, TMP / "http-429-run", 19)
assert calls == ["primary", "backup"], calls
assert result["rc"] == 0 and result["provider"] == "backup", result

# A fallback with an active pause must not start when the primary quota opens the fallback path.
next_check = pc.limit_now() + 600
pc.MODEL_LIMITS.write_text("{}")
pc.MODEL_LIMITS.write_text(json.dumps({"backup": {"since": next_check - 600, "next_check": next_check}}))
calls.clear()


def paused_fallback(role, model, brief, cwd, outdir, pr, _home):
    selected = getattr(model, "name", "")
    calls.append(selected)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "err.txt").write_text("You've hit your usage limit.\n" if selected == "primary" else "")
    return {"rc": 1 if selected == "primary" else 0}


pc._run_agent = paused_fallback
try:
    pc.run_agent("review", pc.resolve_cmd("cmd:primary"), "brief", TMP, TMP / "paused-fallback-run", 20)
except pc.ModelLimit:
    pass
else:
    raise AssertionError("paused fallback command must not start")
assert calls == ["primary"], calls

# A successful fallback must not make later stages retry the quota-limited primary command.
pc.MODEL_LIMITS.write_text("{}")
calls.clear()


def quota_then_fallback(role, model, brief, cwd, outdir, pr, _home):
    selected = getattr(model, "name", "")
    calls.append(selected)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "err.txt").write_text("You've hit your usage limit.\n" if selected == "primary" else "")
    return {"rc": 1 if selected == "primary" else 0}


pc._run_agent = quota_then_fallback
result = pc.run_agent("review", pc.resolve_cmd("cmd:primary"), "brief", TMP, TMP / "quota-fallback-first", 21)
assert result["rc"] == 0, result
result = pc.run_agent("fix", pc.resolve_cmd("cmd:primary"), "brief", TMP, TMP / "quota-fallback-next", 21)
assert result["rc"] == 0 and result["provider"] == "backup", result
assert calls == ["primary", "backup", "backup"], calls  # do not retry the paused primary; use its healthy fallback

# A paused first backup cannot hide a later healthy backup, whether the primary just failed or was already paused.
pc.PROVIDERS_FILE.write_text(json.dumps({
    "primary": {"command": "cmd:primary", "fallbacks": ["paused", "healthy"]},
    "paused": {"command": "cmd:paused", "fallbacks": []},
    "healthy": {"command": "cmd:healthy", "fallbacks": []},
}))
models["commands"].update({name: f"fake-{name} <brief.md>" for name in ("paused", "healthy")})
pc.COMMANDS_FILE.write_text(json.dumps(models))
now = pc.limit_now()
pc.MODEL_LIMITS.write_text(json.dumps({"paused": {"since": now - 60, "next_check": now + 600}}))
calls.clear()


def quota_with_paused_first_backup(role, model, brief, cwd, outdir, pr, _home):
    selected = getattr(model, "name", "")
    calls.append(selected)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "err.txt").write_text("You've hit your usage limit.\n" if selected == "primary" else "")
    return {"rc": 1 if selected == "primary" else 0}


pc._run_agent = quota_with_paused_first_backup
result = pc.run_agent("review", pc.resolve_cmd("cmd:primary"), "brief", TMP, TMP / "healthy-later-backup", 22)
assert result["rc"] == 0 and result["provider"] == "healthy", result
assert calls == ["primary", "healthy"], calls

now = pc.limit_now()
pc.MODEL_LIMITS.write_text(json.dumps({
    "primary": {"since": now - 600, "next_check": now + 600},
    "paused": {"since": now - 60, "next_check": now + 600},
}))
calls.clear()
result = pc.run_agent("review", pc.resolve_cmd("cmd:primary"), "brief", TMP, TMP / "healthy-later-start", 23)
assert result["rc"] == 0 and result["provider"] == "healthy", result
assert calls == ["healthy"], calls
print("PASS")
