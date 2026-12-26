# pr-chain engine: the chain runs flow.json

The engine runs one PR's chain the way `flow.json` says: editing it changes the chain without a Python change.

## What lives where

| flow.json (the kit's program; `[limits]` in pr-chain.toml overrides its limits) | Python (`chain/chain_steps.py`) |
|---|---|
| which step runs next, for every outcome | the body of each step kind: run an agent, merge main, read CI, merge |
| entry points (run, land, approved, seed) | each step returns one outcome word, plus a reason when it ends the run |
| counters, limits, what happens at a limit | the engine loop (`chain/chain_engine.py`) |
| end states, their labels, retryable flags | |
| per-step args: model role, prompt file, verdict kind | |

A new *kind* of step needs one Python function. Reordering, adding or removing steps, rerouting an outcome, changing a
limit, a label, a model role or a prompt is a flow.json edit only.

## Node format

```json
"review": {
  "do": "agent_review",
  "args": {"kind": "review", "role": "review", "prompt": "review.md"},
  "count": "rounds", "limit": "max_rounds", "on_limit": "RESTING",
  "next": {"pass": "audit_needed", "fail": "same_findings", "behind": "drift", "no_verdict": "NO-VERDICT"}
}
```

- `do`: a step function in chain_steps.py. Unknown name: the engine refuses to start (test_flow fails first).
- `args`: passed to the step as a dict.
- `count` / `limit` / `on_limit`: the engine adds 1 to the counter each time it enters the node. Over the limit it goes to
  `on_limit` instead of running the step. Counters live for one run unless the counter is listed in `persist`.
- `next`: outcome word to node or end state. An outcome with no edge ends the run as ERROR naming the node and outcome.
- End state: the engine calls `die(pr, state, why)`; die() keeps the labels, rests and retries it has today.
- `exit_by` (end state): what moves a `waiting` or `parked` state on when nothing in the graph does, such as the batch
  lander or a new push. A held state needs `resume` edges, `retryable`, a label a person acts on, or `exit_by`.

## No dead ends

`chain_engine.dead_ends(flow)` lists places a run can get stuck that the graph shows, and test_flow fails on any:
a node with no path to an end state, a loop of nodes with no counted node that has a `limit` (only `max_steps`
would end it, as ERROR), and a held end state with no way out (see `exit_by`). A step's own `tries < ...` check does
not count: put the bound on the node so the graph proves it.

## Engine rules

1. Start at `entries[<entry>]`: `run` (normal), `land` (`pr-chain land`, READY), `approved` (human-approved, WAITING-CI
   after the gate), `seed` (a person's comment or a never-finished CI goes to the fixer first).
2. Before every node with `"kind": "agent"` the engine checks the STOP file (end state STOPPED).
3. Every node entered and every outcome is a ledger row: `{"stage": "step", "node", "outcome"}`.
4. Global guard: more than `limits.max_steps` nodes in one run ends it as ERROR (no loop can run forever, whatever the JSON says).
5. The engine holds no chain logic. Everything that decides a route is a step returning an outcome.
