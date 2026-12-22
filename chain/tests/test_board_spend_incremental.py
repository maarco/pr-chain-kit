"""The board's spend reader reads only ledger lines added since its last read, so a busy chain's growing ledger
does not make every /api/prs request re-scan the whole history. Stubs only: no gh, no network."""
import fixture_config  # noqa: E402,I001
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import threading
import time

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="spendinc--"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", loader))
loader.exec_module(bd)
bd.WORK = WORK
bd.rates = dict
SEEN = []
bd.run_usage = lambda r: (SEEN.append(r["pr"]), (100, 1.0, ""))[1]

fails = []
def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)

L = WORK / "ledger.jsonl"
def add(text):
    with L.open("a") as fh:
        fh.write(text)
row = lambda pr: json.dumps({"pr": pr, "stage": "agent", "role": "fix", "ts": "2026-12-06T10:00:00"}) + "\n"

add(row(1) + row(2) + json.dumps({"pr": 1, "stage": "end", "ts": "2026-12-06T11:00:00"}) + "\n")
check("first read reads every row", ([r["pr"] for r in bd.spend_runs()], SEEN), ([1, 2, 1], [1, 2]))
SEEN.clear()
check("an unchanged ledger reads nothing", (len(bd.spend_runs()), SEEN), (3, []))

add(row(3) + row(4)[:20])
check("a new row is read alone; a half-written line waits", ([r["pr"] for r in bd.spend_runs()], SEEN), ([1, 2, 1, 3], [3]))
SEEN.clear()
add(row(4)[20:])
check("the rest of that line completes it", ([r["pr"] for r in bd.spend_runs()], SEEN), ([1, 2, 1, 3, 4], [4]))

SEEN.clear()
L.write_text(row(9))
check("a shorter ledger is read again from the start", ([r["pr"] for r in bd.spend_runs()], SEEN), ([9], [9]))

SEEN.clear()
bd.spend_cache["key"] = None
check("a cleared cache reads it all again", ([r["pr"] for r in bd.spend_runs()], SEEN), ([9], [9]))

SEEN.clear()
add(row(6))
bd.run_usage = lambda r: (SEEN.append(r["pr"]), bd.spend_reset(), (100, 1.0, ""))[2]
bd.spend_runs()
bd.run_usage = lambda r: (SEEN.append(r["pr"]), (100, 1.0, ""))[1]
SEEN.clear()
check("rates that change during a read make the next read price every row again", ([r["pr"] for r in bd.spend_runs()], SEEN), ([9, 6], [9, 6]))

bd.PROVIDERS_FILE = WORK / "providers.json"
bd.PROVIDERS_FILE.write_text('{"a":1}')
L.write_text(row(9))
bd.spend_cache.update(key=None, runs=[], pos=0, ino=None)
SEEN.clear()
bd.spend_runs()
old_mtime = bd.PROVIDERS_FILE.stat().st_mtime_ns
bd.PROVIDERS_FILE.write_text('{"b":1}')
os.utime(bd.PROVIDERS_FILE, ns=(old_mtime, old_mtime + 2_000_000_000))
SEEN.clear()
check("provider price edits re-read existing runs", ([r["pr"] for r in bd.spend_runs()], SEEN), ([9], [9]))

SEEN.clear()
L.write_text("[]\nnull\n0\n\"row\"\n" + row(10))
bd.spend_cache.update(key=None, runs=[], pos=0, ino=None)
check("spend reader skips non-object rows and reads the later run", ([r["pr"] for r in bd.spend_runs()], SEEN), ([10], [10]))
check("recent ledger reader skips non-object rows", [r["pr"] for r in bd.ledger_rows()], [10])
check("full ledger reader skips non-object rows", [r["pr"] for r in bd._full_ledger()], [10])

SEEN.clear()
add(row(5))
bd.run_usage = lambda r: (SEEN.append(r["pr"]), time.sleep(0.2), (100, 1.0, ""))[2]  # slow, so the requests overlap
ts = [threading.Thread(target=bd.spend_runs) for _ in range(8)]
[t.start() for t in ts]
[t.join() for t in ts]
check("eight requests at once read the new row once", SEEN, [5])

original_budgets = bd.CONF.budgets
original_spend_runs, original_gh_json = bd.spend_runs, bd.gh_json
del bd.CONF.budgets
bd.spend_runs = list
bd.gh_json = lambda *args, **kwargs: []
bd.table_cache = {"at": 0, "data": None}
missing_budgets_error = None
try:
    bd.spend_table()
except AttributeError as error:
    missing_budgets_error = str(error)
finally:
    bd.CONF.budgets = original_budgets
    bd.spend_runs, bd.gh_json = original_spend_runs, original_gh_json
check("missing budget settings disable estimates", missing_budgets_error, None)

print("\nFAILED: " + ", ".join(fails) if fails else "\nall spend-incremental checks passed")
sys.exit(1 if fails else 0)
