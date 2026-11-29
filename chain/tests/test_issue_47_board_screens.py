"""Human-gate screenshots and approval on the Pull Requests board. Stubs only: no gh, no network."""
import http.server, importlib.machinery, importlib.util, json, os, pathlib, shutil, struct, sys, tempfile, threading, time, urllib.error, urllib.request, zlib

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
WORK = pathlib.Path(tempfile.mkdtemp(prefix="screenswork--"))
os.environ["PR_CHAIN_CONFIG"] = str(ROOT / "chain/tests/test-config.toml")
os.environ["KIT_WORK"] = str(WORK)
l = importlib.machinery.SourceFileLoader("board", str(ROOT / "bin/pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board", l)); l.exec_module(bd)
bd.WORK = WORK
H1, H2 = "1" * 40, "2" * 40
LABEL = bd.CONF.human_label


def put(rel, value):
    p = WORK / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(value, bytes):
        p.write_bytes(value)
    else:
        p.write_text(value)


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)


def tiny_png():
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">2I5B", 1, 1, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00")) + chunk(b"IEND", b"")


def gh_pr():
    return {"number": 1580, "title": "screens gate", "url": "https://github.com/o/r/pull/1580", "author": {"login": "maarco"},
            "headRefName": "feat/screens", "headRefOid": H1, "baseRefName": "main", "isDraft": False, "state": "OPEN",
            "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "reviewDecision": "", "labels": [], "mergedAt": None,
            "closedAt": None, "createdAt": "2026-11-27T10:00:00Z", "updatedAt": "2026-11-27T10:00:00Z",
            "additions": 1, "deletions": 0, "changedFiles": 1, "statusCheckRollup": [], "body": "", "comments": [], "reviews": [],
            "files": [], "commits": [], "closingIssuesReferences": []}


PR = gh_pr()
GH_WRITES = []


def fake_gh_json(key, ttl, args, fresh=False):
    if key.startswith("pr:"):
        data = dict(PR, number=int(key.split(":", 1)[1]))
    else:
        data = []
    bd.gh_cache[key] = (time.time(), data)
    return data


def record_write(args):
    GH_WRITES.append(args)


REAL_GH_JSON = bd.gh_json


def fake_gh_fetch(key, args):
    return fake_gh_json(key, 0, args, fresh=True)


bd.gh_json = fake_gh_json
bd.gh_fetch = fake_gh_fetch
bd.gh_write = record_write
bd.refresh_pick = lambda: None
bd.table.update(loaded=True, at=time.time(), tried=time.time())
put("prs/1580/STATE.json", json.dumps({"status": "AWAIT-HUMAN", "head": H1, "gate_head": H1, "ui_vp": str(WORK / "prs/1580/r1-ui/ui-verdict")}))
PNG = tiny_png()
FILES = ["mcp-empty-desktop-dark.png", "mcp-empty-mobile-light.png"]
for name in FILES:
    put(f"prs/1580/r1-ui/shots/{name}", PNG)

# Review finding (kit47-r4a P2): a PR folder that is itself a symlink must not move the boundary outside WORK/prs.
OUTSIDE = pathlib.Path(tempfile.mkdtemp(prefix="screens-outside--"))
(OUTSIDE / "r1-ui/shots").mkdir(parents=True)
(OUTSIDE / "r1-ui/shots/leak.png").write_bytes(PNG)
(OUTSIDE / "STATE.json").write_text(json.dumps({"status": "AWAIT-HUMAN", "gate_head": H1, "ui_vp": str(WORK / "prs/1582/r1-ui/ui-verdict")}))
(WORK / "prs/1582").symlink_to(OUTSIDE, target_is_directory=True)
assert bd.shot_file(1582, "r1-ui", "leak.png") is None, "served a PNG through a symlinked PR folder"
assert bd.screens_of(1582) is None, "listed PNGs through a symlinked PR folder"
(WORK / "prs/1582").unlink()
shutil.rmtree(OUTSIDE, ignore_errors=True)

try:
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), bd.H)
except OSError as exc:
    if not isinstance(exc, PermissionError):
        raise
    print(f"LOOPBACK_UNAVAILABLE: {exc}")
    assert hasattr(bd, "screens_of"), "screens_of is missing"
    assert hasattr(bd, "approve"), "approve is missing"
    assert bd.screens_of(1580) == {"round": "r1-ui", "head": H1, "files": sorted(FILES)}
    assert bd.screens_of(1581) is None
    assert bd.shot_file(1580, "r1-ui", FILES[0]).read_bytes() == PNG
    assert bd.shot_file(1580, "..", "a.png") is None and bd.shot_file(1580, "r1-ui", "no.txt") is None
    assert bd.pr_detail(1580)["screens"] == {"round": "r1-ui", "head": H1, "files": sorted(FILES)}
    assert bd.pr_detail(1581)["screens"] is None
    put("prs/1580/STATE.json", json.dumps({"status": "AWAIT-HUMAN", "gate_head": H1, "ui_vp": "/tmp/outside/ui-verdict"}))
    assert bd.screens_of(1580) is None
    put("prs/1580/STATE.json", json.dumps({"status": "AWAIT-HUMAN", "gate_head": H1, "ui_vp": str(WORK / "prs/1580/r1-ui/ui-verdict")}))
    assert bd.approve(1580, {"head": H1}, "http://attacker.example", "127.0.0.1")[0] == 403
    assert bd.approve(1580, {"head": H2}, None, "127.0.0.1")[0] in (400, 409)
    put("prs/1580/STATE.json", json.dumps({"status": "RUNNING", "gate_head": H1, "ui_vp": str(WORK / "prs/1580/r1-ui/ui-verdict")}))
    assert bd.approve(1580, {"head": H1}, None, "127.0.0.1")[0] in (400, 409)
    put("prs/1580/STATE.json", json.dumps({"status": "AWAIT-HUMAN", "gate_head": H1, "ui_vp": str(WORK / "prs/1580/r1-ui/ui-verdict")}))
    PR["headRefOid"] = H2
    moved = bd.approve(1580, {"head": H1}, None, "127.0.0.1")
    assert moved[0] in (400, 409) and "the PR moved to 22222222 after these screens; the chain shoots it again" == moved[1].get("error")
    PR["headRefOid"] = H1
    PR["labels"] = [{"name": LABEL}]
    assert bd.approve(1580, {"head": H1}, None, "127.0.0.1")[1].get("saved") == "already approved" and not GH_WRITES
    PR["labels"] = []
    put("ledger.jsonl", "")
    good = bd.approve(1580, {"head": H1}, None, "127.0.0.1")
    assert good[0] == 200 and "approved" in good[1].get("saved", "")
    assert GH_WRITES == [["pr", "edit", "1580", "--add-label", LABEL]], GH_WRITES
    rows = [json.loads(x) for x in (WORK / "ledger.jsonl").read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["stage"] == "board-approve" and rows[0]["head"] == H1, rows
    page = bd.PRS_PAGE.read_text()
    assert "View Screens" in page and "Approve Screens" in page and "/shots/" in page and "keydown" in page
    shutil.rmtree(WORK, ignore_errors=True)
    print("PASS (direct functions; socket cases unavailable)")
    sys.exit(0)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"


def request(path, method="GET", body=None, origin=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    if origin is not None:
        headers["Origin"] = origin
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read()


def api(path):
    st, ctype, data = request(path)
    assert st == 200 and ctype.startswith("application/json"), (st, ctype, data[:200])
    return json.loads(data)


def approve(body, origin=None):
    st, ctype, data = request("/api/pr/1580/approve", "POST", body, origin)
    try:
        return st, json.loads(data)
    except Exception:
        return st, {"raw": data.decode(errors="replace")}


# Detail exposes only in-bound PNGs and keeps STATE status; missing state has no gallery.
d = api("/api/pr/1580")
assert d["chain"]["status"] == "AWAIT-HUMAN", d.get("chain")
assert d["screens"] == {"round": "r1-ui", "head": H1, "files": sorted(FILES)}, d.get("screens")
assert api("/api/pr/1581")["screens"] is None

# The file endpoint serves PNG bytes and rejects encoded traversal, invalid rounds, and non-PNG names.
st, ctype, data = request("/shots/1580/r1-ui/" + FILES[0])
assert st == 200 and ctype.startswith("image/png") and data == PNG, (st, ctype, len(data))
for path in ("/shots/1580/..%2F..%2Fx/a.png", "/shots/1580/../mcp-empty-desktop-dark.png", "/shots/1580/r1-ui/no.txt"):
    assert request(path)[0] == 404, (path, request(path)[0])
put("prs/1580/STATE.json", json.dumps({"status": "AWAIT-HUMAN", "gate_head": H1, "ui_vp": "/tmp/outside/ui-verdict"}))
assert api("/api/pr/1580")["screens"] is None
put("prs/1580/STATE.json", json.dumps({"status": "AWAIT-HUMAN", "gate_head": H1, "ui_vp": str(WORK / "prs/1580/r1-ui/ui-verdict")}))

# Approval rejects cross-origin, incorrect head, wrong state, and a moved PR head.
GH_WRITES.clear()
put("ledger.jsonl", "")
st, result = approve({"head": H1}, "http://attacker.example")
assert st == 403, (st, result)
st, result = approve({"head": H2})
assert st in (400, 409) and "error" in result, (st, result)
put("prs/1580/STATE.json", json.dumps({"status": "RUNNING", "gate_head": H1, "ui_vp": str(WORK / "prs/1580/r1-ui/ui-verdict")}))
st, result = approve({"head": H1})
assert st in (400, 409) and "error" in result, (st, result)
put("prs/1580/STATE.json", json.dumps({"status": "AWAIT-HUMAN", "gate_head": H1, "ui_vp": str(WORK / "prs/1580/r1-ui/ui-verdict")}))
PR["headRefOid"] = H2
st, result = approve({"head": H1})
assert st in (400, 409) and "moved" in result.get("error", "") and H2[:8] in result["error"], (st, result)
PR["headRefOid"] = H1
# A refusal adds no label and no ledger row (the fresh head read refreshes the read cache, as every page load does).
assert not GH_WRITES and (WORK / "ledger.jsonl").read_text() == "", (GH_WRITES, (WORK / "ledger.jsonl").read_text())

# A pre-existing approval is idempotent; a new approval writes the label and one ledger row.
PR["labels"] = [{"name": LABEL}]
st, result = approve({"head": H1})
assert st == 200 and result.get("saved") == "already approved" and not GH_WRITES, (st, result, GH_WRITES)
PR["labels"] = []
put("ledger.jsonl", "")
bd.gh_cache["pr:1580"] = (time.time(), dict(PR, number=1580))
bd.gh_save()
st, result = approve({"head": H1})
assert st == 200 and "approved" in result.get("saved", "") and H1[:8] in result["saved"], (st, result)
# Review follow-up (kit47-r4b P3): the pre-label copy leaves the saved cache too, so a board restart cannot show it.
assert "pr:1580" not in json.loads(bd.GH_CACHE_FILE.read_text()), "the saved cache still holds the pre-label PR"
assert GH_WRITES == [["pr", "edit", "1580", "--add-label", LABEL]], GH_WRITES
rows = [json.loads(x) for x in (WORK / "ledger.jsonl").read_text().splitlines()]
assert len(rows) == 1 and rows[0]["pr"] == 1580 and rows[0]["stage"] == "board-approve" and rows[0]["head"] == H1 and rows[0]["ts"], rows

# Review finding (kit47-r1a/r1b P1): a failed fresh GitHub read must not fall back to a cached head and approve.
def gh_down(key, args):
    raise RuntimeError("gh: could not reach GitHub")


GH_WRITES.clear()
PR["labels"] = []
bd.gh_json, bd.gh_fetch = REAL_GH_JSON, gh_down
bd.gh_cache["pr:1580"] = (time.time(), dict(PR, number=1580, headRefOid=H1))
code, result = bd.approve(1580, {"head": H1}, None, "127.0.0.1")
assert code == 409 and not GH_WRITES, ("approved on a cached head while GitHub was unreachable", code, result, GH_WRITES)
bd.gh_json, bd.gh_fetch = fake_gh_json, fake_gh_fetch

# Review finding (kit47-r1a P2): the label is on the PR once gh_write succeeds; a ledger failure after it is not an error.
(WORK / "ledger.jsonl").unlink()
(WORK / "ledger.jsonl").mkdir()
try:
    code, result = bd.approve(1580, {"head": H1}, None, "127.0.0.1")
except OSError as e:
    code, result = None, {"error": f"raised {type(e).__name__}"}
assert code == 200 and "approved" in result.get("saved", "") and len(GH_WRITES) == 1, (code, result, GH_WRITES)
(WORK / "ledger.jsonl").rmdir()
put("ledger.jsonl", "")

# The Pull Requests page carries both actions and the gallery behavior.
st, ctype, html = request("/prs")
assert st == 200 and "text/html" in ctype and b"View Screens" in html and b"Approve Screens" in html
assert b"/shots/" in html and b"keydown" in html

srv.shutdown(); srv.server_close(); shutil.rmtree(WORK, ignore_errors=True)
print("PASS")
