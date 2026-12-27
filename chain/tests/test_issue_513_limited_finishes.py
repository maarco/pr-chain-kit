"""A GitHub pause inside a workflow step ends the run through finish, then stops LIMITED (#513).

github.Limited is a BaseException, so the engine's `except Exception` let it fly past finish: the PR stayed `running`
locally and its shared claim stayed WORKING with no heartbeat, and only a 45-minute stale-claim takeover could free
it. The step must end as RECOVERY-RETRY through finish (the claim parked for resume, the limit not charged to the PR)
and the run must still stop with Limited so the loop waits out the block."""
import fixture_config  # noqa: I001
import os, pathlib, sys
from types import SimpleNamespace

sys.dont_write_bytecode = True
root = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "chain"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
import chain_engine
import chain_steps
import github
import shared_steps

finished, logs = [], []
lim = github.Limited("graphql", 1797600000)


def boom(ctx, args):
    raise lim


chain_steps.STEPS["boom_513"] = boom
real_visibility = shared_steps._visibility
real_finish = shared_steps.finish
shared_steps.before_node = lambda ctx, node: True
shared_steps.finish = lambda ctx, status, end: finished.append((status, ctx.why)) or status
pc = SimpleNamespace(LIM={"max_steps": 50}, cap_stop=lambda pr: None, log=logs.append,
                     STOPFILE=pathlib.Path("/nonexistent/STOP-513"))
ctx = SimpleNamespace(pc=pc, pr=7, a=None, limits={}, counts={}, why="", ended=None, node=None)
activity = SimpleNamespace(clear=lambda: None, update=lambda *a: None)
ctx.shared = SimpleNamespace(owner=None)
nodes = {"step": {"do": "boom_513", "next": {"done": "MERGED"}}}
ends = {"RECOVERY-RETRY": {"group": "parked"}, "MERGED": {"group": "done"}}

try:
    chain_engine._run_nodes(ctx, None, "step", nodes, ends, activity)
    raise AssertionError("the run must still stop with Limited")
except github.Limited as got:
    assert got is lim, got
assert [s for s, _ in finished] == ["RECOVERY-RETRY"], f"the run must end through finish: {finished}"
assert "GitHub rate limit: paused" in finished[0][1], finished

# finish() and before_node() post a best-effort visibility event first; during the same pause that GitHub write
# raises Limited too, and their `except Exception` let it escape before the claim was parked or released.
event_calls = []


class PausedVisibility:
    def __init__(self, *a, **k):
        pass

    def event(self, event_id, **k):
        event_calls.append(event_id)
        raise lim


sys.modules["shared_visibility"] = SimpleNamespace(Visibility=PausedVisibility)
owner = SimpleNamespace(kind="pr", authority=None, snapshot=None)
vctx = SimpleNamespace(pc=SimpleNamespace(DRY=False, log=logs.append, scrub=str), shared=SimpleNamespace(config={"github": {}}))
real_visibility(vctx, owner, "complete:g:RECOVERY-RETRY", stage="parked", message="ended")
assert event_calls == ["complete:g:RECOVERY-RETRY"], event_calls

# Any other GitHub read inside finish() (the final pr_info, a park) can hit the same pause. It must take finish's
# recoverable path (owner deactivated, RECOVERY-RETRY) and leave the Limited on ctx so the run still stops LIMITED.
def paused_verify(*a):
    raise lim


fowner = SimpleNamespace(kind="pr", number=7, generation="g", run_id="r", resource="res", stopped=False,
                         authority=SimpleNamespace(verify=paused_verify))
fctx = SimpleNamespace(pc=SimpleNamespace(DRY=False, log=logs.append, set_shared_owner=lambda o: None), why="",
                       shared=SimpleNamespace(owner=fowner, config={"github": {}}, verified=True))
assert real_finish(fctx, "LAND-STOPPED", {}) == "RECOVERY-RETRY"
assert fowner.stopped and fctx.shared.owner is None, "finish must deactivate the owner"
assert getattr(fctx, "limited", None) is lim, "the run must still stop LIMITED after finish"

# A step that ends the run itself (the human gate) also goes through finish; a pause inside that finish must still
# stop the run LIMITED.
def gate(ctx, args):
    ctx.ended = "AWAIT-HUMAN"
    return "ended"


def paused_finish(ctx, status, end):
    ctx.limited = lim
    return "RECOVERY-RETRY"


chain_steps.STEPS["gate_513"] = gate
shared_steps.finish = paused_finish
gctx = SimpleNamespace(pc=pc, pr=7, a=None, limits={}, counts={}, why="", ended=None, node=None,
                       shared=SimpleNamespace(owner=None))
try:
    chain_engine._run_nodes(gctx, None, "gate", {"gate": {"do": "gate_513", "next": {}}}, ends, activity)
    raise AssertionError("a pause inside the gate's finish must still stop the run LIMITED")
except github.Limited as got:
    assert got is lim, got

print("test_issue_513_limited_finishes: ok")
