"""Allow More Runs: a person lets one PR parked at the agent-run cap run more agents, from /prs. Stubs only: no gh, no network.

The board writes one agent-runs-granted ledger row with an absolute cap (runs used + the chosen number) and removes the
needs-person label; the chain's agent_run_cap reads that row, and every other PR keeps limits.max_agent_runs_per_pr."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import threading
import urllib.error
import urllib.request

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="allowruns--"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", loader))
loader.exec_module(bd)
bd.WORK = WORK
pc = bd._chain_mod()
pc.LEDGER = WORK / "ledger.jsonl"
pc.LIM["max_agent_runs_per_pr"] = 12

fails = []
def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)

def ledger(*rows):
    (WORK / "ledger.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

def state(n, **st):
    d = WORK / "prs" / str(n)
    d.mkdir(parents=True, exist_ok=True)
    (d / "STATE.json").write_text(json.dumps(st))

CAPPED = {"status": "NEEDS-PERSON", "why": "total agent-run cap reached (14 of 12 across all runs and heads); repeated findings: none recorded"}
WRITES = []
bd.gh_write = lambda args: WRITES.append(args)
bd.gh_save = lambda: None

# ---- the chain's cap: global by default, a grant raises it for that PR only
ledger(*[{"pr": 7, "stage": "agent", "role": "fix"}] * 14, {"pr": 8, "stage": "agent", "role": "fix"})
check("no grant: the global cap", pc.agent_run_cap(7), 12)
(WORK / "ledger.jsonl").open("a").write("not json\n" + json.dumps({"pr": 7, "stage": "agent-runs-granted", "cap": 26}) + "\n")
check("a grant raises that PR's cap", pc.agent_run_cap(7), 26)
check("another PR keeps the global cap", pc.agent_run_cap(8), 12)
(WORK / "ledger.jsonl").open("a").write(json.dumps({"pr": 8, "stage": "agent-runs-granted", "cap": 5}) + "\n")
check("a grant never lowers the cap", pc.agent_run_cap(8), 12)
(WORK / "ledger.jsonl").open("a").write(json.dumps({"pr": 7, "stage": "agent-runs-granted", "cap": "99"}) + "\n")
check("a malformed grant is ignored", pc.agent_run_cap(7), 26)

# ---- the board grant
ledger(*[{"pr": 1236, "stage": "agent", "role": r} for r in ["fix"] * 9 + ["review-fix"] * 5])
state(1236, **CAPPED)
use = bd.run_use(1236)
check("run_use counts runs by role", (use["used"], use["roles"], use["cap"]), (14, {"fix": 9, "review-fix": 5}, 12))
check("a capped PR detail carries the run use", bd.capped(bd.chain_state(1236)), True)
check("other NEEDS-PERSON stops are not the cap", bd.capped({"status": "NEEDS-PERSON", "why": "a new push lifted STUCK 2 times"}), False)

check("only the offered numbers", bd.allow_runs(1236, {"more": 100})[0], 400)
check("true is not a number of runs", bd.allow_runs(1236, {"more": True})[0], 400)
check("a float is not a number of runs", bd.allow_runs(1236, {"more": 6.0})[0], 400)
state(1237, status="NEEDS-PERSON", why="required CI failed only on a platform this chain host does not run")
check("a PR not stopped by the cap is refused", bd.allow_runs(1237, {"more": 12})[0], 409)
check("refusals wrote nothing", (WRITES, "agent-runs-granted" in (WORK / "ledger.jsonl").read_text()), ([], False))

code, data = bd.allow_runs(1236, {"more": 12})
check("a grant answers 200", code, 200)
check("it says where it stops again", "stops again at 26 runs" in data.get("saved", ""), True)
row = json.loads((WORK / "ledger.jsonl").read_text().splitlines()[-1])
check("ledger row: absolute cap, who and how many", {k: row[k] for k in ("pr", "stage", "cap", "more", "used", "by")},
      {"pr": 1236, "stage": "agent-runs-granted", "cap": 26, "more": 12, "used": 14, "by": "board"})
check("the chain now allows it 26 runs", pc.agent_run_cap(1236), 26)
check("the needs-person label comes off", WRITES, [["pr", "edit", "1236", "--remove-label", pc.NEEDS_PERSON_LABEL]])

def gh_down(args):
    raise RuntimeError("HTTP 502")
bd.gh_write = gh_down
code, data = bd.allow_runs(1236, {"more": 6})
check("a label failure still records the grant and says the label is on", (code, "still on" in data["saved"], pc.agent_run_cap(1236)), (200, True, 20))
bd.gh_write = lambda args: WRITES.append(args)

real_count = pc.agent_run_count
def bad_ledger(pr):
    raise SystemExit("agent-run cap cannot read ledger: malformed row")
pc.agent_run_count = bad_ledger
check("an unreadable ledger answers 500 instead of dropping the request", bd.allow_runs(1236, {"more": 6})[0], 500)
pc.agent_run_count = real_count

# ---- the route: same-origin JSON only, like every other board write
srv = bd.BoardHTTPServer(("127.0.0.1", 0), bd.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
def post(path, body, origin=None):
    host = f"127.0.0.1:{srv.server_port}"
    headers = {"Content-Type": "application/json", **({"Origin": origin} if origin else {})}
    req = urllib.request.Request(f"http://{host}{path}", data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, None
check("another site cannot grant runs", post("/api/pr/1236/runs", {"more": 12}, "http://evil.example")[0], 403)
code, data = post("/api/pr/1236/runs", {"more": 24}, f"http://127.0.0.1:{srv.server_port}")
check("same-origin grant goes through", (code, "stops again at 38 runs" in data["saved"]), (200, True))
srv.shutdown()

# ---- the page: the control and the filled styles exist
page = (ROOT / "chain/board/prs.html").read_text()
check("page posts to the runs route", "/api/pr/${d.n}/runs" in page, True)
check("page offers the grant buttons", 'data-runs="go"' in page and "data-more=" in page, True)
check("attention labels are filled", ".at .ah>.warn:first-child{background:var(--warn)" in page, True)

print("\nFAILED: " + ", ".join(fails) if fails else "\nall allow-runs checks passed")
sys.exit(1 if fails else 0)
