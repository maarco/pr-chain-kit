"""Board upgrade HTTP APIs, same-origin protection, migration preview/apply, drain, and restart hook. Stubs only."""
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import shutil
import sys
import tarfile
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.request

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from pr_chain_kit import updates
import fixture_config  # noqa: E402,I001

TMP = pathlib.Path(tempfile.mkdtemp(prefix="board-upg--")).resolve()
WORK = TMP / "work"
WORK.mkdir()
CFG_FILE = pathlib.Path(fixture_config.make())  # this test's private configuration folder: its config.json
SETTINGS_FILE = CFG_FILE.with_name("settings.json")

os.environ["PR_CHAIN_CONFIG"] = str(CFG_FILE)
os.environ["KIT_WORK"] = str(WORK)
loader = importlib.machinery.SourceFileLoader("board_upg", str(ROOT / "bin" / "pr-chain-board"))
bd = importlib.util.module_from_spec(importlib.util.spec_from_loader("board_upg", loader))
loader.exec_module(bd)
bd.WORK = WORK


def make_archive(version="0.2.0", *, manifest=None, config_py: str | None = None):
    files = {
        "pr_chain_kit/__init__.py": f'__version__ = "{version}"\n',
        "pr_chain_kit/cli.py": 'from pathlib import Path\nprint(Path(__file__).resolve().parent.parent)\n',
        "pr_chain_kit/updates.py": "# fixture\n",
        "pr-chain.toml": "[repo]\nslug = 'owner/name'\n",
        "bin/pr-chain": "#!/bin/sh\n",
        "bin/pr-chain-loop": "#!/bin/sh\n",
        "chain/budgets.py": (ROOT / "chain" / "budgets.py").read_text(encoding="utf-8"),
        "chain/github.py": (ROOT / "chain" / "github.py").read_text(encoding="utf-8"),  # the board reads GitHub through it
        "chain/atomic.py": (ROOT / "chain" / "atomic.py").read_text(encoding="utf-8"),
        "chain/board/config.html": "board fixture\n",
        "chain/board/wiki.html": "wiki fixture\n",
        "chain/board/spend.html": "spend fixture\n",
        "chain/board/prs.html": "prs fixture\n",
        "chain/board/issues.html": "issues fixture\n",
        "chain/board/actions.js": (ROOT / "chain/board/actions.js").read_text(encoding="utf-8"),
        "chain/board/cache.js": (ROOT / "chain/board/cache.js").read_text(encoding="utf-8"),
        "chain/board/runs.js": (ROOT / "chain/board/runs.js").read_text(encoding="utf-8"),
        "chain/board/repo.js": (ROOT / "chain/board/repo.js").read_text(encoding="utf-8"),
        "chain/board_actions.py": (ROOT / "chain/board_actions.py").read_text(encoding="utf-8"),
        "chain/config.py": config_py or """from pathlib import Path
class C:
 work=Path('/tmp'); models_file=Path('/dev/null'); board_config=''; checkout=Path('/tmp'); worktree_root=Path('/tmp'); slug=''
CFG=C(); CFG_PATH=Path('/dev/null'); CONFIGURED=True; PROMPTS_USER=Path('/tmp'); PROMPTS_BASE=Path('/tmp')
def ensure_standalone(): pass
def load_flow(): return {'limits': {'prs_at_once': {'value': 1}}}
def gh_bin(): return 'gh'
def prompt_names(): return []
def prompt_file(name): return Path('/tmp') / name
""",
        "chain/procs.py": (ROOT / "chain" / "procs.py").read_text(encoding="utf-8"),
        "chain/shared_activity.py": (ROOT / "chain" / "shared_activity.py").read_text(encoding="utf-8"),
        "chain/recovery.py": (ROOT / "chain" / "recovery.py").read_text(encoding="utf-8"),
        "bin/pr-chain-board": (ROOT / "bin" / "pr-chain-board").read_text(encoding="utf-8"),
        **{f"chain/{name}": (ROOT / "chain" / name).read_text(encoding="utf-8") for name in (*updates.CONTROL_MODULES, "atomic.py")},
    }
    if manifest is not None:
        files["chain/migrations.json"] = json.dumps(manifest)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, value in files.items():
            data = value.encode("utf-8")
            info = tarfile.TarInfo(f"maarco-pr-chain-kit-fixture/{name}")
            info.size = len(data)
            info.mode = 0o755 if name.startswith("bin/") else 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def run_suite(req):
    # 1. Static assets served: /upgrade.js and /repo.js loading it; /config includes Updates card.
    st, ctype, js = req("/upgrade.js")
    assert st == 200 and "javascript" in ctype and "upgrade-dialog" in js and "/api/updates" in js, (st, ctype)
    _, _, repo_js = req("/repo.js")
    assert "/upgrade.js" in repo_js, "repo.js must load /upgrade.js on every board page"
    _, _, cfg_html = req("/config")
    assert "Updates" in cfg_html and "/api/updates" in cfg_html, "config.html must expose Updates controls"

    # 2. Unmanaged install responds cleanly with managed=false.
    bd.UPDATE_ROOT = None
    st, _, raw = req("/api/updates")
    data = json.loads(raw)
    assert st == 200 and data["managed"] is False and data["status"] == "unmanaged", data

    # 3. Managed install: check, toggle auto-update, non-breaking upgrade -> drain -> activate -> restart hook.
    mroot = TMP / "managed"
    updates.install(mroot, ROOT, ROOT / "pr_chain_kit")
    restarts = []
    bd.UPDATE_MODULE = updates
    bd.UPDATE_ROOT = mroot
    bd.BOARD_RELEASE = (mroot / "releases" / "v0.1.0").resolve()
    bd.RESTART_BOARD_FN = lambda selected: restarts.append(selected.name)

    # Cross-origin POST must be rejected with 403.
    st, _, _ = req("/api/updates/check", "POST", {}, origin="http://evil.example")
    assert st == 403, st

    # Toggle auto-updates on/off via POST /api/updates/settings.
    st, _, raw = req("/api/updates/settings", "POST", {"enabled": True})
    assert st == 200 and json.loads(raw)["auto_enabled"] is True, (st, raw)
    assert json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))["updates"]["enabled"] is True
    st, _, raw = req("/api/updates/settings", "POST", {"enabled": False})
    assert st == 200 and json.loads(raw)["auto_enabled"] is False, (st, raw)

    # Non-breaking release check -> available -> upgrade while busy -> drains -> completes -> triggers restart hook.
    updates.latest_release = lambda: ("v0.2.0", make_archive("0.2.0", manifest={
        "schema_version": 1,
        "releases": [{"version": "0.2.0", "breaking": False, "summary": "Faster board", "notes": ["Cleaner logs"], "changes": []}],
    }))
    st, _, raw = req("/api/updates/check", "POST", {})
    checked = json.loads(raw)
    assert st == 200 and checked["status"] == "available" and checked["breaking"] is False, checked

    updates.register_loop(mroot, pid=os.getpid(), slug="org/app", release="v0.1.0", active_chains=1, draining=False)
    st, _, raw = req("/api/updates/upgrade", "POST", {"version": "v0.2.0"})
    draining = json.loads(raw)
    assert st == 200 and draining["status"] == "draining" and draining["active_chains"] == 1, draining

    # Release active chain -> board watcher completes activation & calls restart hook.
    updates.register_loop(mroot, pid=os.getpid(), slug="org/app", release="v0.1.0", active_chains=0, draining=True)
    # Release validation runs sequential 10-second path and 15-second board probes.
    deadline = time.time() + 30
    while not restarts and time.time() < deadline:
        time.sleep(0.1)
    assert restarts == ["v0.2.0"], (restarts, updates.status(mroot))
    assert (mroot / "current").resolve().name == "v0.2.0"

    # 4. Breaking release v0.3.0: upgrade refused, preview works, migrate applies + backs up + upgrades.
    bd.BOARD_RELEASE = (mroot / "releases" / "v0.2.0").resolve()
    restarts.clear()
    breaking_manifest = {
        "schema_version": 1,
        "releases": [
            {
                "version": "0.3.0",
                "breaking": True,
                "summary": "Require land mode",
                "changes": [
                    {
                        "id": "land-mode",
                        "kind": "required",
                        "breaking": True,
                        "title": "Landing mode",
                        "description": "Select pr or batch.",
                        "key": "land.mode",
                        "type": "select",
                        "options": ["pr", "batch"],
                        "default": "pr",
                        "required": True,
                    }
                ],
            }
        ],
    }
    updates.latest_release = lambda: ("v0.3.0", make_archive("0.3.0", manifest=breaking_manifest))
    st, _, raw = req("/api/updates/check", "POST", {})
    brk = json.loads(raw)
    assert st == 200 and brk["status"] == "needs-migration" and brk["breaking"] is True, brk

    st, _, _ = req("/api/updates/upgrade", "POST", {"version": "v0.3.0"})
    assert st == 400, "direct upgrade must be rejected before breaking migration"

    st, _, raw = req("/api/updates/preview", "POST", {"version": "v0.3.0", "answers": {"land-mode": "batch"}})
    prev = json.loads(raw)
    assert st == 200 and prev["valid"] is True and 'mode = "batch"' in prev["diff"], prev

    # Concurrent activation must reject migration without rewriting config or leaving a backup.
    before_cfg = CFG_FILE.read_text(encoding="utf-8")
    before_baks = set(TMP.glob("pr-chain.toml.bak.*"))
    req_file = mroot / "state" / "upgrade-request.json"
    req_file.write_text(json.dumps({"target_version": "v0.3.0", "state": "activating"}), encoding="utf-8")
    try:
        st, _, raw = req("/api/updates/migrate", "POST", {"version": "v0.3.0", "answers": {"land-mode": "batch"}})
        err = json.loads(raw)
        assert st == 400 and "activation" in err.get("error", "").lower(), (st, err)
        assert CFG_FILE.read_text(encoding="utf-8") == before_cfg, "config must stay unchanged when upgrade request is rejected"
        assert set(TMP.glob("pr-chain.toml.bak.*")) == before_baks, "rejected migration must not leave a backup file"
    finally:
        req_file.unlink(missing_ok=True)

    # Even a late failure while recording the upgrade request must roll back pr-chain.toml.
    orig_write_atomic = updates._write_json_atomic

    def _fail_request_write(path, payload):
        if pathlib.Path(path).name == "upgrade-request.json":
            raise OSError("simulated request write failure")
        return orig_write_atomic(path, payload)

    updates._write_json_atomic = _fail_request_write
    try:
        st, _, raw = req("/api/updates/migrate", "POST", {"version": "v0.3.0", "answers": {"land-mode": "batch"}})
        assert st == 400 and "simulated" in json.loads(raw).get("error", ""), (st, raw)
        assert CFG_FILE.read_text(encoding="utf-8") == before_cfg, "config must roll back on late request write error"
        assert set(TMP.glob("pr-chain.toml.bak.*")) == before_baks, "rolled-back migration must clean up its backup"
    finally:
        updates._write_json_atomic = orig_write_atomic

    st, _, raw = req("/api/updates/migrate", "POST", {"version": "v0.3.0", "answers": {"land-mode": "batch"}})
    mig = json.loads(raw)
    assert st == 200 and pathlib.Path(mig["backup"]).is_file(), (st, mig)
    assert tomllib.loads(CFG_FILE.read_text(encoding="utf-8"))["land"]["mode"] == "batch"

    # Allow the same release validation probes to finish before checking restart.
    deadline = time.time() + 30
    while not restarts and time.time() < deadline:
        time.sleep(0.1)
    assert restarts == ["v0.3.0"], (restarts, updates.status(mroot))
    assert (mroot / "current").resolve().name == "v0.3.0"
    updates.unregister_loop(mroot, os.getpid())


def direct_req(path, method="GET", body=None, origin=None):
    if method == "GET":
        if path == "/upgrade.js":
            p = getattr(bd, "UPGRADE_JS", None)
            if p is None or not p.is_file():
                return 404, "text/plain", "not found"
            return 200, "text/javascript; charset=utf-8", p.read_text(encoding="utf-8")
        if path == "/repo.js":
            return 200, "text/javascript; charset=utf-8", bd.REPO_JS.read_text(encoding="utf-8")
        if path == "/config":
            return 200, "text/html; charset=utf-8", bd.CONFIG_PAGE.read_text(encoding="utf-8")
        if path == "/api/updates":
            return 200, "application/json", json.dumps(bd.updates_view())
        return 404, "text/plain", "not found"
    if origin and origin.split("://", 1)[-1] != "127.0.0.1":
        return 403, "application/json", json.dumps({"error": "same-origin JSON only"})
    status, data = bd.handle_updates_post(path, body or {})
    return status, "application/json", json.dumps(data)


def main():
    original_latest = updates.latest_release
    srv = None
    try:
        try:
            srv = bd.BoardHTTPServer(("127.0.0.1", 0), bd.H)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            with urllib.request.urlopen(base + "/config", timeout=5) as probe:
                assert probe.status == 200
        except (PermissionError, urllib.error.URLError) as exc:
            if isinstance(exc, urllib.error.URLError) and not isinstance(exc.reason, PermissionError):
                raise
            if srv is not None:
                srv.shutdown()
                srv.server_close()
                srv = None
            run_suite(direct_req)
            print("board upgrades: direct functions (loopback unavailable): ok")
            return

        def http_req(path, method="GET", body=None, origin=None):
            data = json.dumps(body).encode("utf-8") if body is not None else None
            headers = {"Content-Type": "application/json"} if data is not None else {}
            if origin is not None:
                headers["Origin"] = origin
            request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(request, timeout=20) as resp:
                    return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode("utf-8")
            except urllib.error.HTTPError as exc:
                return exc.code, exc.headers.get("Content-Type", ""), exc.read().decode("utf-8")

        run_suite(http_req)
        print("board upgrades: api/same-origin/settings/drain/breaking-preview-migrate/restart: ok")
    finally:
        updates.latest_release = original_latest
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
