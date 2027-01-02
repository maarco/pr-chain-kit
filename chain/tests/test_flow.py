"""flow.json is the chain's program (ENGINE.md). This test fails when it cannot run: an unknown step, an outcome a step can
return with no edge, an edge to nowhere, an unreachable node, a limit nobody reads, an end state the code sets that the graph
lacks, or labels that disagree with the code. No gh, no agents."""
import fixture_config  # noqa: E402,I001
import ast
import atexit
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

tmp = pathlib.Path(tempfile.mkdtemp(prefix="flow--prc"))
atexit.register(shutil.rmtree, tmp, True)
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(tmp / "work")
os.environ["PR_CHAIN_WT_ROOT"] = str(tmp / "wt")
root = pathlib.Path(__file__).resolve().parents[2]
src = root / "bin/pr-chain"
loader = importlib.machinery.SourceFileLoader("prchain", str(src))
sys.dont_write_bytecode = True
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader("prchain", loader)); loader.exec_module(pc)
__import__("gh_legacy").offline()  # no test reaches the real gh (#353)
import chain_engine, chain_steps  # noqa: E402  on sys.path once pr-chain is loaded
flow = json.loads(chain_engine.FLOW_PATH.read_text())
steps_src = (root / "chain/chain_steps.py").read_text()
text = src.read_text() + steps_src + (root / "chain/chain_engine.py").read_text()
fails = []
def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok: fails.append(name)

nodes, ends, limits = flow["nodes"], flow["end_states"], flow["limits"]
check("the engine finds nothing that would stop it mid-run", chain_engine.check(flow), [])

# ---- every outcome word a step can return has an edge at every node that runs that step
fns = {f.name: f for f in ast.parse(steps_src).body if isinstance(f, ast.FunctionDef)}
def outs(e, seen):
    """Outcome words an expression can evaluate to: string constants, both arms of an if, dict values and .get defaults,
    and whatever a called step helper returns. Call arguments (dict keys, messages) are not outcomes."""
    if isinstance(e, ast.Constant) and isinstance(e.value, str) and re.fullmatch(r"[a-z_]+", e.value):
        return {e.value}
    if isinstance(e, ast.IfExp):
        return outs(e.body, seen) | outs(e.orelse, seen)
    if isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id in fns and e.func.id not in seen:
        return returns(e.func.id, seen)
    if isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute) and e.func.attr == "get" and isinstance(e.func.value, ast.Dict):
        return set().union(*(outs(v, seen) for v in e.func.value.values), *(outs(x, seen) for x in e.args[1:]))
    return set()
def returns(name, seen=()):
    out = set()
    for r in (x for x in ast.walk(fns[name]) if isinstance(x, ast.Return) and x.value is not None):
        out |= outs(r.value, seen + (name,))
    return out - {"ended"}
step_of = {fn.__name__: k for k, fn in chain_steps.STEPS.items()}
missing = []
for nid, nd in nodes.items():
    fn = chain_steps.STEPS[nd["do"]].__name__
    missing += [f"{nid} ({nd['do']}) can return {o!r}" for o in sorted(returns(fn)) if o not in nd["next"]]
check("every outcome a step can return has an edge", missing, [])

# ---- reachability: every node and end state can be reached from start
seen, todo = set(), [flow["start"]]
while todo:
    n = todo.pop()
    if n in seen:
        continue
    seen.add(n)
    nd = nodes.get(n, {})
    todo += list(nd.get("next", {}).values()) + ([nd["on_limit"]] if nd.get("on_limit") else [])
    todo += list(ends.get(n, {}).get("resume", {}).values())
check("every node is reachable from start", sorted(set(nodes) - seen), [])
reach_by_code = {"ERROR", "STOPPED", "MODEL-LIMIT"}  # the engine itself routes here (exceptions, max_steps, STOP before an agent, a model command out of usage)
check("every end state is reachable", sorted(k for k in ends if k not in seen | reach_by_code and not ends[k].get("unused")), [])
check("every resume edge lands on a node", [(s, t) for s, v in ends.items() for t in v.get("resume", {}).values() if t not in nodes], [])

# ---- dead ends: a node that cannot finish, a loop nothing bounds, a parked state with no way out
check("flow.json has no dead ends", chain_engine.dead_ends(flow), [])
def _flow(nodes_, ends_):
    return {"start": "a", "nodes": nodes_, "end_states": ends_}
_done = {"DONE": {"group": "finished"}}
check("dead ends: a node that cannot reach an end state is found",
      chain_engine.dead_ends(_flow({"a": {"do": "x", "next": {"ok": "b"}}, "b": {"do": "x", "next": {"ok": "a"}},
                                    "c": {"do": "x", "next": {"ok": "DONE"}}}, _done)),
      ["a: no path to an end state", "b: no path to an end state", "loop a -> b has no counted node with a limit"])
check("dead ends: a loop with a counted, limited node passes",
      chain_engine.dead_ends(_flow({"a": {"do": "x", "count": "r", "limit": "max_rounds", "on_limit": "DONE", "next": {"again": "b", "ok": "DONE"}},
                                    "b": {"do": "x", "next": {"ok": "a"}}}, _done)), [])
check("dead ends: a loop without a counted node is found",
      chain_engine.dead_ends(_flow({"a": {"do": "x", "next": {"again": "b", "ok": "DONE"}},
                                    "b": {"do": "x", "next": {"ok": "a"}}}, _done)),
      ["loop a -> b has no counted node with a limit"])
check("dead ends: an inner loop that avoids the limited node is found",
      chain_engine.dead_ends(_flow({"a": {"do": "x", "count": "n", "limit": "max_rounds", "on_limit": "DONE", "next": {"ok": "DONE", "go": "b"}},
                                    "b": {"do": "x", "next": {"stay": "b", "back": "a"}}}, _done)),
      ["loop b has no counted node with a limit"])
check("dead ends: an on_limit edge back into its own loop is found",
      chain_engine.dead_ends(_flow({"a": {"do": "x", "count": "n", "limit": "max_rounds", "on_limit": "a", "next": {"ok": "DONE", "go": "a"}}}, _done)),
      ["a: on_limit stays inside its own loop"])
check("dead ends: a waiting state with no resume, retry, label or exit_by is found",
      chain_engine.dead_ends(_flow({"a": {"do": "x", "next": {"ok": "HELD"}}}, {"HELD": {"group": "waiting"}})),
      ["HELD: waiting with no way out (resume, retryable, label or exit_by)"])
check("dead ends: exit_by names who moves a held state on",
      chain_engine.dead_ends(_flow({"a": {"do": "x", "next": {"ok": "HELD"}}}, {"HELD": {"group": "parked", "exit_by": "a new push"}})), [])
_long_flow = {f"n{i}": {"do": "x", "next": {"go": f"n{i + 1}"}} for i in range(1200)}
_long_flow["n1199"]["next"] = {"go": "DONE"}
check("dead ends: a long acyclic flow is classified", chain_engine.dead_ends(_flow(_long_flow, _done)), [])

# ---- end states: everything the code can set is in the graph
not_status = {"FAIL", "PASS", "BEHIND", "CONFLICT", "STACK-DOWN", "GREEN", "DISPUTE", "FIXED", "BLOCKED", "OPEN", "BLOCKED POLICY", "DRY"}
emitted = set()
for line in text.splitlines():
    if "die(" in line and "def die" not in line:
        emitted |= set(re.findall(r'"([A-Z]{2,}(?:-[A-Z]+)*)"', line)) - not_status
emitted |= {"CI-RED", "CI-TIMEOUT", "CI-HEAD-MOVED", "CI-MISSING", "MERGED", "LAND-STOPPED", "AWAIT-HUMAN"}
check("every end state the code sets is in flow.json", sorted(emitted - set(ends)), [])
check("retryable states come from the configured workflow", sorted(pc.RETRYABLE),
      sorted(k for k, v in chain_engine.load_flow()["end_states"].items() if v.get("retryable")))

# ---- limits: every one is read (by the code or by a node), none is hardcoded beside it
used = set(re.findall(r'LIM\["([a-z_]+)"\]', text)) | {v["limit"] for v in nodes.values() if v.get("limit")}
check("every limit in flow.json is read", sorted(set(limits) - used), [])
check("nothing reads a limit flow.json lacks", sorted(used - set(limits)), [])
check("default per-PR agent-run cap is 24", limits["max_agent_runs_per_pr"]["value"], 24)
check("default escalation ceiling is 48", limits["agent_runs_ceiling"]["value"], 48)
operator_docs = (root / "docs/OPERATOR.md").read_text()
example_config = (root / "pr-chain.toml").read_text()
check("operator docs state the agent-run defaults", "24 by default" in operator_docs and "48 by default" in operator_docs, True)
check("example config states the agent-run defaults",
      "# max_agent_runs_per_pr = 24" in example_config and "# agent_runs_ceiling = 48" in example_config, True)
for const, key in (("RETRY_CAP", "retry_cap"), ("LAND_TRIES", "land_tries"), ("DRIFT_TRIES", "drift_tries"),
                   ("LAND_FIX_CAP", "land_fix_cap"), ("REDESIGN_TRIES", "redesign_tries"), ("REST_STOP", "rest_stop")):
    check(f"{const} equals flow.json {key}", getattr(pc, const), limits[key]["value"])
for flag, key in (("max-rounds", "max_rounds"), ("max-audits", "max_audits"), ("max-ui", "max_ui")):
    check(f"--{flag} validates caps and defaults to flow.json {key}",
          bool(re.search(rf'"--{flag}", type=limit_arg, default=LIM\["{key}"\]', text)), True)

# ---- labels and roles
labels = flow["labels"]
check("every end-state label has a description", sorted(v["label"] for v in ends.values() if v.get("label") and v["label"] not in labels), [])
check("needs_person_label has a description", flow["needs_person_label"] in labels, True)
check("descriptions fit GitHub's 100 characters", [k for k, v in labels.items() if len(v) > 100], [])
check("code labels the same states as flow.json", pc.CHAIN_LABELS, {k: v["label"] for k, v in ends.items() if v.get("label")})
roles = set(pc.MODEL_ROLES) | {"redesign"}
check("every agent node names a real role", [(n, v.get("args", {}).get("role")) for n, v in nodes.items()
                                             if v.get("kind") == "agent" and v.get("args", {}).get("role") not in roles], [])
check("every counter in the docs names a real limit", [k for k, v in flow["counters"].items() if v.get("limit") and v["limit"] not in limits], [])

# ---- -1 means unlimited, everywhere : tool calls, the agent timeout, any limit a node reads
import math, types  # noqa: E401,E402
check("agent_calls covers every stage the code budgets", sorted(flow.get("agent_calls", {})),
      ["addendum", "build", "escalate", "fix", "gate", "redesign", "review", "scout", "ui"])

# The flow engine must park before any agent when required CI is pending, and unreadable status must remain retryable.
ci_flow = {
    "start": "start_run",
    "nodes": {
        "start_run": {"do": "start_run", "next": {"ok": "pr_open"}},
        "pr_open": {"do": "pr_open", "next": {"closed": "CLOSED", "not_ours": "NOT-OURS", "ok": "ci_pending"}},
        "ci_pending": {"do": "ci_pending_review", "next": {"pending": "WAITING-CI", "settled": "READY"}},
    },
    "end_states": {s: {"means": s} for s in ("CLOSED", "NOT-OURS", "WAITING-CI", "READY")},
    "limits": {},
}
saved_ci = {k: getattr(pc, k) for k in ("DRY", "ci_pending", "ci_landing_status", "pr_info", "branch_head", "chain_label", "log", "ledger",
                                       "release", "cleanup_pr", "run_agent", "run_chain")}
pc.DRY = False
pc.pr_info = lambda pr: {"state": "OPEN", "author": {"login": next(iter(pc.OUR_AUTHORS))}, "files": [], "headRefOid": "flow-head"}
pc.branch_head = lambda info: "flow-head"
pc.chain_label = pc.log = pc.ledger = lambda *a, **k: None
pc.release = pc.cleanup_pr = lambda *a, **k: None
agent_calls, chain_calls = [], []
pc.run_agent = lambda *a, **k: (agent_calls.append(a), {})[1]
pc.run_chain = lambda *a, **k: (chain_calls.append(a), "ran")[1]
saved_remote = chain_engine.shared_steps.remote_resume_candidates
chain_engine.shared_steps.remote_resume_candidates = lambda probe: []  # this fixture has no origin to read: no remote-only PRs
def flow_ci_case(pr, reader):
    pc.state_path(pr).unlink(missing_ok=True)
    pc.ci_pending = reader
    def landing_status(_pr, head):
        return ("pending", ["ci/tests"]) if reader(_pr, head) else ("green", [])
    pc.ci_landing_status = landing_status
    error = None
    try:
        result = chain_engine.run(vars(pc), pr, types.SimpleNamespace(), flow=ci_flow)
    except RuntimeError as exc:  # the test checks unreadable status becomes a wait, not an engine failure
        result, error = None, exc
    state_path = pc.state_path(pr)
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    return result, error, state

wait_result, wait_error, wait_state = flow_ci_case(601, lambda pr, head: True)
check("flow CI wait: pending checks park at WAITING-CI", (wait_result, wait_error is None), ("WAITING-CI", True))
check("flow CI wait: pending checks persist the head timer", (wait_state.get("ci_wait"), wait_state.get("head"),
      "flow-head" in wait_state.get("ci_wait_at", {}), wait_state.get("ci_wait_long")), ("review", "flow-head", True, False))
check("flow CI wait: pending checks launch no agent", agent_calls, [])
pc.ci_pending = lambda pr, head: False
pc.resume_all(types.SimpleNamespace())
check("flow CI wait: resume launches no fixer", chain_calls, [])

def unreadable_flow_status(pr, head):
    raise RuntimeError("required-check status unreadable")

unreadable_result, unreadable_error, unreadable_state = flow_ci_case(602, unreadable_flow_status)
check("flow CI wait: unreadable status stays held",
      (unreadable_result, unreadable_error is None, unreadable_state.get("ci_wait")), ("WAITING-CI", True, "review"))

settled_result, settled_error, settled_state = flow_ci_case(603, lambda pr, head: False)
check("flow CI wait: completed checks continue into review", (settled_result, settled_error is None), ("READY", True))
for k, v in saved_ci.items():
    setattr(pc, k, v)
chain_engine.shared_steps.remote_resume_candidates = saved_remote

check("a -1 call budget is no limit", all(pc.CAPS[k] == math.inf for k, v in flow.get("agent_calls", {}).items() if v < 0), True)
check("limits: -1 reads as no limit", [k for k, v in limits.items() if v["value"] < 0 and pc.LIM[k] != math.inf], [])
check("agent timeout defaults to 60 minutes", (limits.get("agent_timeout_minutes", {}).get("value"), getattr(pc, "AGENT_TIMEOUT", "missing")), (60, 3600))
check("engine: --max-rounds -1 is no limit", chain_engine.limit_of(types.SimpleNamespace(a=types.SimpleNamespace(max_rounds=-1), pc=pc), "max_rounds"), math.inf)
check("engine: --max-rounds -2 does not mean no limit", chain_engine.limit_of(types.SimpleNamespace(a=types.SimpleNamespace(max_rounds=-2), pc=pc), "max_rounds"), -2)
(tmp / "p").mkdir(); (tmp / "p" / "t.md").write_text("{{CALLS_RULE}}")
pc.config.SHARED_PROMPTS["t.md"] = tmp / "p" / "t.md"  # prompts come from the configuration, not a folder
check("brief: no limit says so, never 'inf tool calls'", pc.render("t.md", CALLS=math.inf, CALLS_SOFT=math.inf).startswith("No tool-call limit"), True)
check("brief: a set budget still reads as a number", pc.render("t.md", CALLS=80, CALLS_SOFT=72).startswith("You have 80 tool calls. At 72"), True)
check("no brief states its own call budget: every one uses {{CALLS_RULE}}", sorted(f.name for f in (root / "chain/prompts").glob("*.md")
      if "{{CALLS}}" in f.read_text() or re.search(r"\b\d+ tool calls", f.read_text())), [])

# every claude profile that streams JSON passes --verbose: claude -p refuses stream-json without it and the agent dies in 2 s
# as NO-VERDICT (replay 11-16 23:46: the gate moved to claude-haiku-max and #1180's gate died that way)
cmds = json.loads((root / "chain/commands.json").read_text())
check("claude stream-json profiles pass --verbose", sorted(k for k, v in cmds.items() if v.startswith("claude ") and "stream-json" in v
                                                          and "--verbose" not in v), [])

# the builder stops at max_open_prs chain PRs (11-17: a CI jam made every PR WAITING-CI, so auto built 23 new PRs);
# outside authors' PRs don't count
pc.WORK.mkdir(parents=True, exist_ok=True)
real_gh, cap = pc.gh_json, pc.LIM["max_open_prs"]
pc.LIM["max_open_prs"] = 3
pc.current_shared_owner = lambda: types.SimpleNamespace(kind="issue", number=1, supervisor=None)  # the issue is owned


class _PastTheCap(Exception):
    """Raised by the first thing build_issue does after the open-PR cap, so a check can tell it went on."""


def _past_the_cap(_n):
    raise _PastTheCap


def _builds():
    try:
        return pc.build_issue(1, None)
    except _PastTheCap:
        return "went on"


real_issue_dir, pc.issue_dir = pc.issue_dir, _past_the_cap
pc.gh_json = lambda *a: [{"author": {"login": "owner"}}] * 2 + [{"author": {"login": "bot"}}] + [{"author": {"login": "someone"}}] * 9
check("builder: at the open-PR cap it builds nothing", pc.build_issue(1, None).startswith("skipped: 3 chain PRs are open"), True)
pc.gh_json = lambda *a: [{"author": {"login": "owner"}}] * 2 + [{"author": {"login": "someone"}}] * 9
check("builder: under the cap it goes on (outside PRs don't count)", _builds(), "went on")
pc.LIM["max_open_prs"] = math.inf
check("builder: max_open_prs -1 never caps", _builds(), "went on")
pc.gh_json, pc.LIM["max_open_prs"] = real_gh, cap
pc.issue_dir = real_issue_dir

# an approved PR whose required CI is red goes through the normal run (rerun or fixer), not the landing shortcut (#1184 11-16)
saved = {k: getattr(pc, k) for k in ("human_signal", "ci_red", "DRY", "main_flake_rerun")}
pc.DRY, pc.human_signal, pc.main_flake_rerun = False, (lambda pr, st: ("approved", None)), (lambda pr, head, bad: False)
st_ok = {"gate_head": "a" * 40}
pc.ci_red = lambda pr, head: [{"name": "ci/tests"}]
check("approval: red CI drops the landing shortcut", pc.standing_approval(1, {}, st_ok, "a" * 40), None)
pc.ci_red = lambda pr, head: []
check("approval: green or pending CI keeps it", pc.standing_approval(1, {}, st_ok, "a" * 40), st_ok)
for k, v in saved.items():
    setattr(pc, k, v)

# Load the entry point with a configured -2 round cap, as opposed to a CLI override.
configured_settings = json.loads((root / "chain/tests/test-settings.json").read_text())
configured_settings["limits"] = {"max_rounds": -2}
configured_env = os.environ.copy()
configured_env.update(PR_CHAIN_CONFIG=fixture_config.make(configured_settings), KIT_WORK=str(tmp / "configured-work"),
                      PR_CHAIN_WT_ROOT=str(tmp / "configured-wt"))
configured_load = (
    "import importlib.machinery, importlib.util; "
    f"loader = importlib.machinery.SourceFileLoader('configured_prchain', {str(src)!r}); "
    "module = importlib.util.module_from_spec(importlib.util.spec_from_loader('configured_prchain', loader)); "
    "loader.exec_module(module); print(module.LIM['max_rounds'])"
)
configured_result = subprocess.run([sys.executable, "-B", "-c", configured_load], cwd=root, env=configured_env,
                                   capture_output=True, text=True, check=False)
check("configured max_rounds -2 stays finite", (configured_result.returncode, configured_result.stdout.strip()), (0, "-2"))

print("\nFAILED: " + ", ".join(fails) if fails else "\nall flow checks passed")
sys.exit(1 if fails else 0)
