"""At the agent-run cap an escalation agent decides: CONTINUE grants the PR more runs, ESCALATE parks it for a person.
Stubs only: the agent is a function that writes decision.md; no gh, no network."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="escalate--"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("prchain_escalate", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
pc.WORK, pc.LEDGER, pc.DRY = WORK, WORK / "ledger.jsonl", False
pc.LIM["max_agent_runs_per_pr"], pc.LIM["agent_runs_ceiling"] = 12, 36

fails = []
def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)

def ledger(n, pr=7):
    pc.LEDGER.write_text("".join(json.dumps({"pr": pr, "stage": "agent", "role": "fix"}) + "\n" for _ in range(n)))

CALLS = []
def agent(answer):
    def run(role, model, brief, cwd, outdir, pr):
        CALLS.append((role, model, pr, (outdir / "history.md").exists(), "#7" in brief.read_text()))
        pc.ledger(stage="agent", pr=pr, role=role)
        if isinstance(answer, Exception):
            raise answer
        (outdir / "decision.md").write_text(answer)
        return {"rc": 0}
    return run

ledger(5)
check("under the cap: no stop, no agent", pc.cap_stop(7), None)

ledger(12)
pc.ESCALATE_MODEL = None
check("no escalation model: parks as before", pc.cap_stop(7).startswith("total agent-run cap reached (12 of 12"), True)

pc.ESCALATE_MODEL = "gate-model"
pc.run_agent = agent("CONTINUE\nreviewers found new real problems each round and main conflicts cost four runs\n")
check("CONTINUE: the PR keeps going", pc.cap_stop(7), None)
check("the escalation agent ran once as its own role", CALLS, [("escalate", "gate-model", 7, True, True)])
check("CONTINUE grants another cap of runs past the escalation run", pc.agent_run_cap(7), 25)
row = [json.loads(x) for x in pc.LEDGER.read_text().splitlines() if "agent-runs-granted" in x][-1]
check("the grant says who and why", (row["by"], "main conflicts" in row["why"]), ("escalation-agent", True))
check("under the new cap no second escalation", (pc.cap_stop(7), len(CALLS)), (None, 1))

ledger(12, pr=8)
pc.run_agent = agent("ESCALATE\nthe same missing test finding came back after three fixes\n")
why = pc.cap_stop(8)
check("ESCALATE parks with the agent's reason", "escalation agent: the same missing test finding came back" in why, True)
check("ESCALATE grants nothing", pc.agent_run_cap(8), 12)

ledger(12, pr=9)
pc.run_agent = agent("maybe\n")
check("an unclear answer escalates", "did not decide (MAYBE)" in pc.cap_stop(9), True)
ledger(12, pr=10)
pc.run_agent = agent(RuntimeError("agent crashed"))
check("an agent failure reports the missing decision cause", "failed before writing a decision.md (RuntimeError)" in pc.cap_stop(10), True)

ledger(36, pr=11)
CALLS.clear()
pc.run_agent = agent("CONTINUE\nx\n")
pc.LEDGER.open("a").write(json.dumps({"pr": 11, "stage": "agent-runs-granted", "cap": 36}) + "\n")
why = pc.cap_stop(11)
check("at the ceiling no agent runs and a person decides", ("ceiling of 36 runs" in why, CALLS), (True, []))

ledger(30, pr=12)
pc.LEDGER.open("a").write(json.dumps({"pr": 12, "stage": "agent-runs-granted", "cap": 30}) + "\n")
pc.run_agent = agent("CONTINUE\nmoving\n")
pc.cap_stop(12)
check("a grant never passes the ceiling", pc.agent_run_cap(12), 36)

engine = (ROOT / "chain/chain_engine.py").read_text()
check("the flow engine uses the same cap stop", "pc.cap_stop(pr)" in engine, True)

print("\nFAILED: " + ", ".join(fails) if fails else "\nall escalation checks passed")
sys.exit(1 if fails else 0)
