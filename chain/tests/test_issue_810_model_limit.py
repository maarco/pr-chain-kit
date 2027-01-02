"""A model command that is out of usage pauses its stages; it is not a failed review (#810).

A `cmd:` model with no fallback ended every agent in two seconds with the account's usage-limit message. Each dead
agent counted as a stage with no verdict, so every pull request lost its retries and ended with chain/needs-person.
The run must end MODEL-LIMIT, no other pull request may start an agent with that command before its next one-word check,
and another command keeps running."""
import fixture_config  # noqa: I001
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
import time
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[2]
TMP = pathlib.Path(tempfile.mkdtemp(prefix="limit--prc"))
atexit.register(shutil.rmtree, TMP, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(TMP / "work")
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("prchain810", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain810", loader))
loader.exec_module(pc)
chain_engine = importlib.import_module("chain_engine")
chain_steps = importlib.import_module("chain_steps")
shared_steps = importlib.import_module("shared_steps")

pc.PROVIDERS_FILE.write_text(json.dumps({}))  # no provider, so no fallback
models = json.loads(pc.COMMANDS_FILE.read_text())
models["commands"] = {name: f"fake-{name} <brief.md>" for name in ("solo", "other", "notime")}
pc.COMMANDS_FILE.write_text(json.dumps(models))
home = TMP / "stage-home"
home.mkdir()
pc.config.make_stage_home = lambda: home
pc.config.remove_stage_home = lambda _path: None
pc.LIM["daily_token_cap"] = math.inf
logs = []
real_log = pc.log
pc.log = lambda message: (logs.append(message), real_log(message))

WITH_TIME = "You've hit your usage limit. (...) try again at Dec 26th, 2026 2:49 PM.\n"
NO_TIME = "You've hit your usage limit.\n"
NAMED = time.mktime(time.strptime("Dec 26 2026 2:49 PM", "%b %d %Y %I:%M %p"))  # the message gives local time
START = NAMED - 40 * 3600
clock = [START]
pc.limit_now = lambda: clock[0]
calls = []
dead = {"solo": WITH_TIME, "notime": NO_TIME}


def fake_attempt(role, model, brief, cwd, outdir, pr, _home, _profile=None):
    name = getattr(model, "name", "")
    calls.append((name, pr))
    outdir.mkdir(parents=True, exist_ok=True)
    if name in dead:
        (outdir / "err.txt").write_text(dead[name])
        return {"rc": 1, "secs": 2}
    return {"rc": 0}


pc._run_agent = fake_attempt


def start(name, pr, role="review"):
    return pc.run_agent(role, pc.resolve_cmd(f"cmd:{name}"), "brief", TMP, TMP / f"run-{name}-{pr}-{len(calls)}", pr)


def limited(name, pr, role="review"):
    try:
        start(name, pr, role)
    except pc.ModelLimit as stop:
        return str(stop)
    raise AssertionError(f"{name} for #{pr} must stop with ModelLimit")


# 1. The dead agent ends its stage with its own stop, and the log says which command and until when.
why = limited("solo", 17)
assert calls == [("solo", 17)], calls
assert "solo" in why and "out of usage" in why, why
assert pc.model_limit_until("solo") == START + pc.LIM["model_limit_pause_minutes"] * 60
assert any("solo" in line and "out of usage" in line for line in logs), logs
state = json.loads(pc.state_path(17).read_text())
assert state.get("limit_model") == "solo" and not state.get("retries"), state

# 2. No stage of any pull request starts an agent with that command before its next check.
for role in ("fix", "ui", "build", pc.ESCALATE_ROLE):
    limited("solo", 18, role)
assert calls == [("solo", 17)], calls

# 3. A stage that uses another command keeps running.
assert start("other", 18)["rc"] == 0
assert calls[-1] == ("other", 18), calls

# 4. pick holds the stopped pull request while the pause lasts, and says why.
head = "a" * 40
pc.set_state(17, status="MODEL-LIMIT", head=head, why=why)
view = {"number": 17, "headRefOid": head, "author": {"login": "owner"}}
held = pc.owner_reason(view, "")
assert held and "solo" in held and "out of usage" in held, held

# 5. Once the command answers its next check, the pull request is free again and the stage starts, with no person.
clock[0] = START + pc.LIM["model_limit_pause_minutes"] * 60
dead.pop("solo")
free = pc.owner_reason(view, "")
assert not free or ("out of usage" not in free and "already ended" not in free), free
assert start("solo", 17)["rc"] == 0
assert calls[-2:] == [("solo", 17), ("solo", 17)], calls  # one-word check, then the real stage

# 6. A message that names no time pauses for the setting, not for a number in the code.
limited("notime", 19)
assert pc.model_limit_until("notime") == clock[0] + pc.LIM["model_limit_pause_minutes"] * 60
pc.LIM["model_limit_pause_minutes"] = 5
dead["other"] = NO_TIME
limited("other", 19)
assert pc.model_limit_until("other") == clock[0] + 300

# 7. An ordinary failure is still an ordinary failure.
dead["plain"] = "invalid configuration"
models["commands"]["plain"] = "fake-plain <brief.md>"
pc.COMMANDS_FILE.write_text(json.dumps(models))
assert start("plain", 20)["rc"] == 1
assert pc.model_limit_until("plain") == 0

# 8. The end state costs no retry and no label, and the engine ends the run with it even when a repository's own
# workflow file is older than this end state.
assert "MODEL-LIMIT" in pc.FLOW["end_states"] and "MODEL-LIMIT" not in pc.RETRYABLE
assert not pc.FLOW["end_states"]["MODEL-LIMIT"].get("label")
finished = []


def out_of_usage(ctx, args):
    raise pc.ModelLimit("cmd:solo is out of usage")


chain_steps.STEPS["limit_810"] = out_of_usage
shared_steps.before_node = lambda ctx, node: True
shared_steps.finish = lambda ctx, status, end: finished.append((status, ctx.why, end.get("group"))) or status
engine_pc = SimpleNamespace(LIM={"max_steps": 50}, cap_stop=lambda pr: None, log=logs.append,
                            STOPFILE=pathlib.Path("/nonexistent/STOP-810"))
activity = SimpleNamespace(clear=lambda: None, update=lambda *a: None)
nodes = {"review": {"do": "limit_810", "kind": "agent", "count": "rounds", "next": {"pass": "MERGED"}}}
for ends in ({"MERGED": {"group": "done"}}, pc.FLOW["end_states"]):
    ctx = SimpleNamespace(pc=engine_pc, pr=17, a=None, limits={}, counts={"rounds": 0}, why="", ended=None, node=None,
                          shared=SimpleNamespace(owner=None))
    assert chain_engine._run_nodes(ctx, None, "review", nodes, ends, activity) == "MODEL-LIMIT"
    assert ctx.counts["rounds"] == 0, "a stage stopped by the limit is not a round"
assert [row[0] for row in finished] == ["MODEL-LIMIT", "MODEL-LIMIT"], finished
assert all("out of usage" in row[1] and row[2] == "parked" for row in finished), finished

# 9. An atomic pause-state write failure falls back to the atomic text writer.
write_text_atomic = sys.modules["atomic"].write_text_atomic

limit_file = TMP / "model-limit-atomic-failure.json"
saved_limits, saved_writer = pc.MODEL_LIMITS, pc.write_json_atomic
saved_text_writer = getattr(pc, "write_text_atomic", None)
attempted = []


def fail_json_atomic(path, rows, **kwargs):
    raise OSError("atomic replacement failed")


def record_text_atomic(path, text):
    attempted.append((path, text))
    return write_text_atomic(path, text)


pc.MODEL_LIMITS, pc.write_json_atomic, pc.write_text_atomic = limit_file, fail_json_atomic, record_text_atomic
expected_limits = {"solo": {"until": clock[0]}}
try:
    pc.write_model_limits(expected_limits)
finally:
    pc.MODEL_LIMITS, pc.write_json_atomic = saved_limits, saved_writer
    if saved_text_writer is None:
        del pc.write_text_atomic
    else:
        pc.write_text_atomic = saved_text_writer
assert attempted == [(limit_file, json.dumps(expected_limits, indent=1) + "\n")], attempted
assert json.loads(limit_file.read_text()) == expected_limits, limit_file.read_text()

print("test_issue_810_model_limit: ok")
