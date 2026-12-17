"""A fixer that disputes the chain's own findings (red fold, red CI) goes to the escalation agent, not straight to a person:
CONTINUE runs the next round with the fixer's evidence, ESCALATE parks the PR with the agent's reason.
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
WORK = pathlib.Path(tempfile.mkdtemp(prefix="dispute--"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("prchain_dispute", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
pc.WORK, pc.LEDGER, pc.DRY = WORK, WORK / "ledger.jsonl", False
pc.LIM["max_agent_runs_per_pr"], pc.LIM["agent_runs_ceiling"] = 30, 60

fails = []
def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)

SEEN = []
def agent(answer):
    def run(role, model, brief, cwd, outdir, pr):
        SEEN.append({"role": role, "brief": brief.read_text(), "dispute": (outdir / "dispute.md").read_text(),
                     "history": (outdir / "history.md").read_text(), "dir": outdir.name})
        if isinstance(answer, Exception):
            raise answer
        (outdir / "decision.md").write_text(answer)
        return {"rc": 0}
    return run

pc.LEDGER.write_text("".join(json.dumps({"pr": 262, "stage": "agent", "role": "fix"}) + "\n" for _ in range(9)))
pc.LEDGER.write_text(pc.LEDGER.read_text() + json.dumps({"pr": 262, "stage": "escalation", "kind": "dispute",
                                                            "decision": "CONTINUE", "reason": "same failure returned"}) + "\n")
vp = WORK / "prs" / "262" / "r2-fold-red.md"
vp.parent.mkdir(parents=True)
vp.write_text("FAIL\nFindings:\n- P1 fold:0 - tests fail once origin/main is merged\n    AssertionError: agent did not start\n")
note = "The test passed alone and the merged suite passed its cases; no finding reproduced."

pc.ESCALATE_MODEL = None
check("no escalation model: a person, as before", pc.judge_dispute(262, vp, note)[0], "ESCALATE")

pc.ESCALATE_MODEL = "gate-model"
pc.run_agent = agent("CONTINUE\nthe startup test is timing-sensitive and passed on rerun\n")
check("CONTINUE upholds the dispute", pc.judge_dispute(262, vp, note), ("CONTINUE", "the startup test is timing-sensitive and passed on rerun"))
s = SEEN[-1]
check("the agent runs as the escalation role", s["role"], "escalate")
check("the agent sees prior dispute decisions", ("kind='dispute'" in s["history"], "decision='CONTINUE'" in s["history"]), (True, True))
check("it gets the dispute brief, not the run-cap brief", ("disputed the chain's own findings" in s["brief"], "reached its agent-run limit" in s["brief"]), (True, False))
check("it reads both the findings and the fixer's evidence", ("agent did not start" in s["dispute"], "passed alone" in s["dispute"]), (True, True))
check("its folder is apart from run-cap escalations", s["dir"], "esc-9-dispute")
row = [json.loads(x) for x in pc.LEDGER.read_text().splitlines() if '"escalation"' in x][-1]
check("the ledger records a dispute decision", (row["kind"], row["decision"]), ("dispute", "CONTINUE"))

pc.run_agent = agent("ESCALATE\nthe failing test covers code this PR changes\n")
check("ESCALATE leaves it to a person with the reason", pc.judge_dispute(262, vp, note), ("ESCALATE", "the failing test covers code this PR changes"))
pc.run_agent = agent(RuntimeError("agent crashed"))
check("an agent that cannot run leaves it to a person", pc.judge_dispute(262, vp, note)[0], "ESCALATE")
pc.run_agent = agent("MAYBE\n")
check("an unclear answer leaves it to a person", pc.judge_dispute(262, vp, note)[0], "ESCALATE")

# Both engines route the dispute through the judge instead of parking it outright.
src = (ROOT / "bin/pr-chain").read_text()
steps = (ROOT / "chain/chain_steps.py").read_text()
check("the hand-written loop asks the judge", "decision, reason = judge_dispute(pr, vp, note)" in src, True)
check("the flow engine asks the judge", "pc.judge_dispute(pr, ctx.vp, note)" in steps, True)

print("\nFAILED: " + ", ".join(fails) if fails else "\nall synthetic-dispute checks passed")
sys.exit(1 if fails else 0)
