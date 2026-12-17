"""Issue #30: the board's Wiki page shows batch landing. GET /api/config carries land_mode from the loaded [land] config;
GET /wiki carries the Batch Land step, its rules, the header's landing mode and the Loop Lap order. Stubs only: no gh, no network."""
import fixture_config  # noqa: E402,I001
import importlib.machinery, importlib.util, json, os, pathlib, re, shutil, sys, tempfile, threading, time, urllib.request
sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="wikibatch--"))
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()  # no [land] table, so the mode is the default "pr"
os.environ["KIT_WORK"] = str(WORK)  # set before the import: the board reads its paths then, so nothing real is touched
l = importlib.machinery.SourceFileLoader("board", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", l)); l.exec_module(bd)
bd.WORK = WORK


# stubs: GitHub reads, the pr-chain pick run and the LiteLLM download are replaced; neither page needs them
def fake_gh_json(key, ttl, args, fresh=False):
    bd.gh_cache[key] = (time.time(), [])
    return []


bd.gh_json = fake_gh_json
bd.refresh_pick = lambda: None
bd.table.update(loaded=True, at=time.time(), tried=time.time())  # no LiteLLM download

srv = bd.BoardHTTPServer(("127.0.0.1", 0), bd.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
RESULTS = []


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=30) as r:
        return r.status, r.headers.get("Content-Type", ""), r.read().decode()


def check(name, ok):
    RESULTS.append((name, bool(ok)))
    print(("ok   " if ok else "FAIL ") + name)


# /api/config: land_mode is the loaded [land] mode; the test config has none, so "pr"
st, ctype, body = get("/api/config")
assert st == 200 and ctype.startswith("application/json"), (st, ctype)
cfg = json.loads(body)
check('/api/config has land_mode "pr" (test-config/config.json has no [land])', cfg.get("land_mode") == "pr")
saved = bd.CONF.land_mode  # the value follows the loaded config at request time, not a constant: flip it, read it, restore it
bd.CONF.land_mode = "batch"
check('/api/config land_mode follows the loaded config ("batch")', json.loads(get("/api/config")[2]).get("land_mode") == "batch")
bd.CONF.land_mode = saved

# /wiki: the batch step, its rules, the header's landing mode, the Loop Lap order
st, ctype, html = get("/wiki")
assert st == 200 and "text/html" in ctype, (st, ctype)
for needle in ("Batch Land", "end of every resume",
               "Batch mode: main is merged in only for a conflict or a base older than max_base_age_hours, never just because the PR is behind.",
               "Batch mode: the chain ends BATCH-READY instead: the PR is approved at its audited head and marked ready, not merged; Batch Land lands it.",
               "Batch mode: each lap ends with Batch Land."):
    check(f"/wiki has {needle[:70]!r}", needle in html)
check("/wiki header: Landing shows the loop's landing mode", "<span>Landing <b>${D.land_mode==='batch'?'batch':'one PR at a time'}</b></span>" in html)
check("/wiki STEPS has the batch step", "batch:{t:'Batch Land'" in html)
lane = re.search(r"\['loop','Loop Lap',\[([^\]]*)\]", html)
ids = re.findall(r"'(\w+)'", lane.group(1)) if lane else []
after = ids[ids.index("resume") + 1] if "resume" in ids and ids.index("resume") + 1 < len(ids) else None
check(f"Loop Lap lane has batch right after resume (lane: {ids})", after == "batch")

srv.shutdown()
srv.server_close()
shutil.rmtree(WORK, ignore_errors=True)
failed = [n for n, ok in RESULTS if not ok]
if failed:
    print(f"{len(failed)} of {len(RESULTS)} cases failed")
    sys.exit(1)
print("PASS")
