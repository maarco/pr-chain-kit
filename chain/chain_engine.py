"""pr-chain engine: runs flow.json (see ENGINE.md). Start at flow["start"], run each node's `do` step, follow next[outcome].
It holds no chain logic: every routing decision is a step's outcome word plus an edge in flow.json."""
import json
import os
from collections import defaultdict
from copy import copy
from pathlib import Path
from types import SimpleNamespace

import chain_steps
import github
import shared_activity
import shared_config
import shared_steps

import config  # noqa: E402
FLOW_PATH = config.FLOW_FILE  # the loaded configuration's workflow file; only chain/tests/test_flow.py reads it
STEPS = {**chain_steps.STEPS, **shared_steps.STEPS}


class Live:
    """Attribute view of bin/pr-chain's globals, read on every access, so a test stub on the module reaches every step."""

    def __init__(self, g):
        object.__setattr__(self, "_g", g)

    def __getattr__(self, k):
        try:
            return self._g[k]
        except KeyError:
            raise AttributeError(k) from None


def limit_of(ctx, key):
    v = getattr(ctx.a, key, None)  # --max-rounds and friends override flow.json for one run; -1 = no limit
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float("inf") if v == -1 else v
    if key in ctx.limits:
        return ctx.limits[key]
    return ctx.pc.LIM[key]


def stage_arguments(arguments, node):
    """Resolve this step's model from the selected profile and per-run CLI overrides."""
    requested = node.get("settings", {}).get("model_role")
    if requested is None:
        return arguments
    target = (node.get("args") or {}).get("role") or {
        "shared_build": "build", "shared_scout": "scout"
    }.get(node["do"])
    if target is None:
        raise ValueError(f"{node['do']} has no agent role to configure")
    if requested == target:
        return arguments
    model = getattr(arguments, f"{requested}_model", None)
    if not model:
        raise ValueError(f"no model is configured for role {requested}")
    scoped = copy(arguments)
    setattr(scoped, f"{target}_model", model)
    return scoped


def check(flow, steps=None):
    """Problems that would stop the engine mid-run, found before it starts: unknown steps, edges to nowhere."""
    steps = STEPS if steps is None else steps
    nodes, ends = flow["nodes"], flow["end_states"]
    bad = [f"{k}: unknown step {v['do']!r}" for k, v in nodes.items() if v["do"] not in steps]
    bad += [f"{k}: {o} -> {t} goes nowhere" for k, v in nodes.items() for o, t in v["next"].items() if t not in nodes and t not in ends]
    bad += [f"{k}: on_limit -> {v['on_limit']} goes nowhere" for k, v in nodes.items() if v.get("on_limit") and v["on_limit"] not in nodes
            and v["on_limit"] not in ends]
    if flow["start"] not in nodes:
        bad.append(f"start {flow['start']!r} is not a node")
    return bad


def _cycles(out, keep):
    """Strongly connected groups of `keep` that contain a cycle."""
    vertices = [v for v in out if v in keep]
    reverse = {v: [] for v in vertices}
    for v in vertices:
        for w in out[v]:
            if w in reverse:
                reverse[w].append(v)

    seen, finished = set(), []
    for root in vertices:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(w for w in out[root] if w in reverse))]
        while stack:
            v, children = stack[-1]
            w = next(children, None)
            if w is None:
                finished.append(v)
                stack.pop()
            elif w not in seen:
                seen.add(w)
                stack.append((w, iter(t for t in out[w] if t in reverse)))

    seen, groups = set(), []
    for root in reversed(finished):
        if root in seen:
            continue
        group, stack = [], [root]
        seen.add(root)
        while stack:
            v = stack.pop()
            group.append(v)
            for w in reverse[v]:
                if w not in seen:
                    seen.add(w)
                    stack.append(w)
        groups.append(group)

    order = {v: i for i, v in enumerate(vertices)}
    groups.sort(key=lambda group: min(order[v] for v in group))
    return [g for g in groups if len(g) > 1 or g[0] in out[g[0]]]


def dead_ends(flow):
    """Places a run can get stuck that the graph itself shows: a node with no path to an end state, a loop with no
    counted node to bound it (only max_steps would stop it, as STOPPED), and a waiting or parked end state that names
    no way out (resume edges, retryable, a label a person acts on, or exit_by: what moves it on outside the graph)."""
    nodes, ends = flow["nodes"], flow["end_states"]
    out = {k: [t for t in [*v["next"].values(), v.get("on_limit")] if t] for k, v in nodes.items()}
    finishes = set(ends)
    changed = True
    while changed:
        changed = False
        for k, ts in out.items():
            if k not in finishes and any(t in finishes for t in ts):
                finishes.add(k)
                changed = True
    bad = [f"{k}: no path to an end state" for k in nodes if k not in finishes]
    # loops: with every counted, limited node taken out, no cycle may remain (each loop must pass a bound), and a
    # limit's on_limit edge must leave the loop it guards
    order = {k: i for i, k in enumerate(nodes)}
    limited = {k for k, v in nodes.items() if v.get("count") and v.get("limit")}
    for group in _cycles(out, set(nodes) - limited):
        bad.append("loop " + " -> ".join(sorted(group, key=order.get)) + " has no counted node with a limit")
    home = {k: frozenset(g) for g in _cycles(out, set(nodes)) for k in g}
    for k in sorted(limited, key=order.get):
        t = nodes[k].get("on_limit")
        if t in nodes and k in home and t in home[k]:
            bad.append(f"{k}: on_limit stays inside its own loop")
    for k, v in ends.items():
        if v.get("group") in ("waiting", "parked") and not (v.get("resume") or v.get("retryable") or v.get("label")
                                                            or v.get("exit_by")):
            bad.append(f"{k}: {v['group']} with no way out (resume, retryable, label or exit_by)")
    return bad


RELEASE_END_FIELDS = ("group", "retryable")  # what an end state means to the program; its texts and labels belong to the saved file


def release_end_states():
    """The end states of this release: the shipped workflow (it alone has the shared steps' states), then flow.json."""
    chain = Path(__file__).resolve().parent
    ends = {}
    for path in (chain.parent / "docs/specs/github-coordination/proposed/workflow.json", chain / "flow.json"):
        if path.is_file():
            ends.update(json.loads(path.read_text(encoding="utf-8"))["end_states"])
    return ends


def workflow_differences(flow):
    """What a saved workflow says differently from this release: end states (the release wins) and limits (the file wins)."""
    release = release_end_states()
    saved_ends = flow.get("end_states", {})
    found = [f"{name} is missing from the saved workflow" for name in release if name not in saved_ends]
    found += [f"{name}.{field} is {end.get(field)!r}, the release's {release[name].get(field)!r} is used"
              for name, end in saved_ends.items() if name in release
              for field in RELEASE_END_FIELDS if end.get(field) != release[name].get(field)]
    limits = json.loads(Path(__file__).with_name("flow.json").read_text(encoding="utf-8"))["limits"]
    saved_limits = flow.get("limits", {})
    missing_limits = [f"limit {name} is missing (release {entry['value']:g})"
                      for name, entry in limits.items() if name not in saved_limits]
    differences = [f"limit {name} {entry['value']:g} (release {limits[name]['value']:g})"
                   for name, entry in saved_limits.items()
                   if name in limits and entry["value"] != limits[name]["value"]]
    return found + missing_limits + differences


def load_flow():
    """Load the shared graph from the configuration's workflow."""
    shared = getattr(config, "SHARED_CONFIG", None)
    flow = shared.get("workflow")
    if not isinstance(flow, dict):
        raise TypeError("split configuration workflow must be an object")
    # Do not mutate the configuration snapshot held by the loader. The normal config's explicit
    # limit overrides retain their old precedence over the values in the workflow file.
    flow = json.loads(json.dumps(flow))
    for name in shared_config.AGENT_RETRY_NODES:  # added to this copy only: the saved workflow is part of every checkpoint's fingerprint
        if name in flow["nodes"]:
            flow["nodes"][name].setdefault("next", {}).setdefault("machine_failure", "RECOVERY-RETRY")
    # An upgrade never rewrites a saved workflow, so a state fixed in a release would stay broken there (#748).
    release = release_end_states()
    for name, end in flow.get("end_states", {}).items():
        for field in RELEASE_END_FIELDS if name in release else ():
            end.pop(field, None)
            if field in release[name]:
                end[field] = release[name][field]
    for key, value in getattr(config.CFG, "limits", {}).items():
        if key not in flow.get("limits", {}):
            raise ValueError(f"configured limit {key!r} is absent from shared workflow")
        flow["limits"][key]["value"] = value
    # An upgrade never rewrites a saved workflow, so a result a release adds to a step would end the run there with ERROR (#759).
    release = Path(__file__).resolve().parents[1] / "docs/specs/github-coordination/proposed/workflow.json"
    targets = {*flow["nodes"], *flow["end_states"]}
    for name, node in json.loads(release.read_text(encoding="utf-8"))["nodes"].items():
        saved = flow["nodes"].get(name, {})
        if saved.get("do") == node["do"]:
            saved["next"] = {**{result: target for result, target in node["next"].items() if target in targets}, **saved["next"]}
    for name in ("agent_timeout_minutes", "daily_token_cap"):
        if name in flow.get("limits", {}):
            config.agent_limit(flow["limits"][name]["value"], name)
    for role, value in flow.get("agent_calls", {}).items():
        config.agent_limit(value, f"agent_calls.{role}")
    return flow


def run(g, pr, a, from_gate=False, approved=None, seed=None, flow=None, *, entry=None, context=None):
    pc = Live(g)
    flow = flow or load_flow()
    problems = check(flow)
    if problems:
        pc.log("shared workflow is invalid: " + "; ".join(problems)[:300])
        return "ERROR"
    nodes, ends = flow["nodes"], flow["end_states"]
    limits = {k: (float("inf") if v["value"] == -1 else v["value"]) for k, v in flow.get("limits", {}).items()}
    ctx = SimpleNamespace(pc=pc, pr=pr, a=a, from_gate=from_gate, approved=approved, seed=seed,
                          counts=defaultdict(int), why="", ended=None, node=None,
                          external_entry=entry, limits=limits, external_context=dict(context or {}))
    chain_steps.init(ctx)
    shared_steps.init(ctx)
    work = getattr(pc, "WORK", None) if not pc.DRY else None
    with shared_activity.Activity(work) as activity:
        return _run_nodes(ctx, a, flow["start"], nodes, ends, activity)


def _finish(ctx, status, end):
    recorder = getattr(ctx.pc, "stage_failure_ended", None)
    if callable(recorder):
        try:
            recorder(ctx, status)
        except Exception as exc:  # noqa: BLE001 -- breaker bookkeeping must not suppress workflow completion
            ctx.pc.log(f"shared stage failure tracking could not finish safely: {str(exc)[:160]}")
    result = shared_steps.finish(ctx, status, end)
    if result != status and callable(recorder):
        try:
            recorder(ctx, result)
        except Exception as exc:  # noqa: BLE001 -- breaker bookkeeping must not suppress workflow completion
            ctx.pc.log(f"shared stage failure tracking could not finish safely: {str(exc)[:160]}")
    if getattr(ctx, "limited", None) is not None:
        raise ctx.limited  # finished and parked for resume; the run itself still stops LIMITED (#513)
    return result


def _run_nodes(ctx, a, start, nodes, ends, activity):
    pc, limits = ctx.pc, ctx.limits
    at, steps = start, 0
    while True:
        # An issue can hand off to a different numbered PR during this run.
        pr = ctx.pr
        if at in ends:
            return _finish(ctx, at, ends[at])
        steps += 1
        if steps > limits.get("max_steps", pc.LIM["max_steps"]):
            ctx.why, at = f"flow ran {steps - 1} nodes without reaching an end state; last node {at}", "ERROR"
            continue
        node, ctx.node = nodes[at], at
        if node.get("settings", {}).get("enabled") is False:
            ctx.why, at = f"workflow step {at} is disabled in the shared configuration", "STOPPED"
            continue
        if node.get("kind") == "agent":
            why = pc.cap_stop(pr)
            if why:
                ctx.why = why
                at = "NEEDS-PERSON"
                continue
        uncount = node.get("uncount")
        if uncount:
            ctx.counts[uncount] -= 1
        count = node.get("count")
        if count:
            ctx.counts[count] += 1
            if node.get("limit") and ctx.counts[count] > limit_of(ctx, node["limit"]):
                ctx.why = node.get("why", f"{count} reached its limit").format(count=ctx.counts[count], limit=limit_of(ctx, node["limit"]))
                # Every saved workflow carries this claim as fixed text; it holds only when the last fixer pushed (#824).
                ctx.why = ctx.why.replace(chain_steps.FIX_PUSHED, ctx.last_fix)
                at = node["on_limit"]
                continue
        if node.get("kind") == "agent" and pc.STOPFILE.exists():
            ctx.why, at = "STOP file", "STOPPED"
            continue
        scope = getattr(pc, "set_shared_operation_scope", None)
        if callable(scope):
            counts = ",".join(f"{key}={value}" for key, value in sorted(ctx.counts.items()))
            scope(f"{at}:{counts}")
        if not shared_steps.before_node(ctx, node):
            activity.clear()
            at = "CLAIMED"
            continue
        gate = getattr(pc, "stage_failure_gate", None)
        try:
            waiting = gate(ctx, node) if callable(gate) else None
        except Exception as exc:  # noqa: BLE001 -- a broken breaker store parks work for recovery
            if count:
                ctx.counts[count] -= 1
            if uncount:
                ctx.counts[uncount] += 1
            ctx.why = f"shared stage failure gate could not read safely at {at}: {str(exc)[:160]}"
            pc.log(f"#{pr} {ctx.why}")
            status = "RECOVERY-RETRY"
            return _finish(ctx, status, ends.get(status, {"group": "parked", "means": ctx.why}))
        if waiting:
            if count:
                ctx.counts[count] -= 1
            if uncount:
                ctx.counts[uncount] += 1
            activity.clear()
            ctx.stage_failure_wait = waiting
            ctx.why = waiting.get("why") or f"stage {at} is waiting for its shared machine failure to clear"
            at = "STAGE-BROKEN"
            continue
        activity.update(ctx.shared.owner, at)
        # chain_steps holds the workflow's handlers (claim, seed, fold_main, land, ...), so it is looked up first.
        # The shared registry contains only the split-manifest handlers, while validation uses the merged registry above.
        handler = chain_steps.STEPS.get(node["do"])
        if handler is None:
            handler = shared_steps.STEPS[node["do"]]
        try:
            ctx.a = stage_arguments(a, node)
            workflow_scope = getattr(pc, "workflow_stage_scope", None)
            if callable(workflow_scope):
                with workflow_scope(at, ctx):
                    outcome = handler(ctx, node.get("args") or {})
            else:
                outcome = handler(ctx, node.get("args") or {})
            completed = getattr(pc, "stage_failure_succeeded", None)
            if callable(completed):
                try:
                    next_state = ctx.ended if outcome == "ended" else node["next"].get(outcome)
                    completed(ctx, at, outcome, next_state)
                except Exception as exc:  # noqa: BLE001 -- breaker bookkeeping must not change a completed step
                    pc.log(f"shared stage success tracking could not finish safely at {at}: {str(exc)[:160]}")
        except Exception as exc:
            if isinstance(exc, getattr(pc, "AgentRunLimit", ())):
                ctx.why = str(exc)
                at = "NEEDS-PERSON"
                continue
            ctx.why = f"shared workflow step {at} failed safely: {str(exc)[:160]}"
            pc.log(f"#{pr} {ctx.why}")
            at = "RECOVERY-RETRY"
            continue
        except github.Limited as lim:  # a BaseException: without this the claim stayed WORKING with no heartbeat (#513)
            ctx.why, ctx.limited = f"shared workflow step {at} stopped: {lim}", lim
            pc.log(f"#{pr} {ctx.why}")
            at = "RECOVERY-RETRY"
            continue
        finally:
            ctx.a = a
        if outcome == "ended":  # the step ended the run itself (the human gate posts and parks); its status stands
            status = str(ctx.ended or "RECOVERY-RETRY")
            return _finish(ctx, status, ends.get(status, {"group": "parked", "means": ctx.why or status}))
        pc.log(f"#{pr} [{at}] {outcome}")
        nxt = node["next"].get(outcome)
        if nxt is None:
            ctx.why, at = f"flow.json: node {at} has no edge for outcome {outcome!r}", "ERROR"
            continue
        at = nxt
