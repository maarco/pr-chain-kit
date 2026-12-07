"""pr-chain engine: runs flow.json (see ENGINE.md). Start at flow["start"], run each node's `do` step, follow next[outcome].
It holds no chain logic: every routing decision is a step's outcome word plus an edge in flow.json."""
import json
import os
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

import chain_steps

import config  # noqa: E402
FLOW_PATH = config.FLOW_FILE  # PR_CHAIN_FLOW: try a variant; [limits] in pr-chain.toml applies on top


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
    return ctx.pc.LIM[key]


def check(flow):
    """Problems that would stop the engine mid-run, found before it starts: unknown steps, edges to nowhere."""
    nodes, ends = flow["nodes"], flow["end_states"]
    bad = [f"{k}: unknown step {v['do']!r}" for k, v in nodes.items() if v["do"] not in chain_steps.STEPS]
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


def run(g, pr, a, from_gate=False, approved=None, seed=None, flow=None):
    pc = Live(g)
    flow = flow or config.load_flow()
    problems = check(flow)
    if problems:
        return pc.die(pr, "ERROR", "flow.json: " + "; ".join(problems)[:300])
    nodes, ends = flow["nodes"], flow["end_states"]
    ctx = SimpleNamespace(pc=pc, pr=pr, a=a, from_gate=from_gate, approved=approved, seed=seed, counts=defaultdict(int), why="",
                          ended=None, node=None)
    chain_steps.init(ctx)
    at, steps = flow["start"], 0
    while True:
        if at in ends:
            if ends[at].get("no_die"):
                return at
            return pc.die(pr, at, ctx.why or ends[at]["means"])
        steps += 1
        if steps > pc.LIM["max_steps"]:
            ctx.why, at = f"flow ran {steps - 1} nodes without reaching an end state; last node {at}", "ERROR"
            continue
        node, ctx.node = nodes[at], at
        if node.get("kind") == "agent":
            why = pc.cap_stop(pr)
            if why:
                ctx.why = why
                return pc.die(pr, "NEEDS-PERSON", ctx.why)
        if node.get("uncount"):
            ctx.counts[node["uncount"]] -= 1
        if node.get("count"):
            c = node["count"]
            ctx.counts[c] += 1
            if node.get("limit") and ctx.counts[c] > limit_of(ctx, node["limit"]):
                ctx.why = node.get("why", f"{c} reached its limit").format(count=ctx.counts[c], limit=limit_of(ctx, node["limit"]))
                at = node["on_limit"]
                continue
        if node.get("kind") == "agent" and pc.STOPFILE.exists():
            ctx.why, at = "STOP file", "STOPPED"
            continue
        outcome = chain_steps.STEPS[node["do"]](ctx, node.get("args") or {})
        if outcome == "ended":  # the step ended the run itself (the human gate posts and parks); its status stands
            return ctx.ended
        pc.log(f"#{pr} [{at}] {outcome}")
        nxt = node["next"].get(outcome)
        if nxt is None:
            ctx.why, at = f"flow.json: node {at} has no edge for outcome {outcome!r}", "ERROR"
            continue
        at = nxt
