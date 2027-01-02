"""Exercise the v0.1.13 upgrade entry points in a private home."""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROBE = """import sys
from pathlib import Path
chain_dir = Path(sys.argv[1])
sys.path.insert(0, str(chain_dir))
import config
if hasattr(config, 'configure_standalone'):
    config.configure_standalone()
    if (chain_dir / 'flow.json').is_file() and hasattr(config, 'load_flow'):
        config.load_flow()
"""
BOARD_PROBE = """import importlib.machinery, importlib.util, sys, urllib.request
from http.server import ThreadingHTTPServer
import socketserver
from threading import Thread
sys.path.insert(0, sys.argv[1] + '/chain')
loader=importlib.machinery.SourceFileLoader('pr_chain_board_probe', sys.argv[1] + '/bin/pr-chain-board')
spec=importlib.util.spec_from_loader(loader.name, loader); board=importlib.util.module_from_spec(spec); loader.exec_module(board)
class ProbeServer(ThreadingHTTPServer):
 def server_bind(self):
  socketserver.TCPServer.server_bind(self)
  self.server_name, self.server_port = self.server_address
server=ProbeServer(('127.0.0.1', 0), board.H); Thread(target=server.serve_forever, daemon=True).start()
try:
 for route in ('/', '/config', '/wiki', '/spend', '/prs', '/issues'):
  with urllib.request.urlopen('http://127.0.0.1:%d%s' % (server.server_port, route), timeout=120) as response:
   assert response.status == 200 and response.headers.get_content_type() == 'text/html', route
 for route in ('/cache.js', '/actions.js', '/runs.js', '/repo.js'):
  with urllib.request.urlopen('http://127.0.0.1:%d%s' % (server.server_port, route), timeout=120) as response:
   assert response.status == 200 and response.headers.get_content_type() == 'text/javascript', route
finally: server.shutdown(); server.server_close()
"""


def run(args, env):
    return subprocess.run([sys.executable, "-B", *args], check=False, capture_output=True, text=True, env=env, cwd=ROOT, timeout=120)


def first_starts(env, order=()):
    """Start the loop and the board on an old installation: together, or one after the other in `order`. Returns how often
    each of them said where the configuration now lives."""
    commands = {"loop": [str(ROOT / "bin/pr-chain-loop")], "board": ["-c", BOARD_PROBE.split("class ProbeServer", 1)[0], str(ROOT)]}
    running, said = {}, {}

    def finish(name):
        process = running[name]
        try:
            _, stderr = process.communicate(timeout=120)
            assert process.returncode == 0, stderr
            said[name] = stderr.count("configuration now lives")
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait()

    for name in order or commands:
        running[name] = subprocess.Popen([sys.executable, "-B", *commands[name]], env=env, cwd=ROOT,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if order:
            finish(name)
    for name in set(running) - set(said):
        finish(name)
    return said


def test_parked_work(home, env):
    """The shared scheduler can claim unclaimed PRs, but batch landing needs an existing claim."""
    script = textwrap.dedent("""\
        import importlib.machinery
        import importlib.util
        import json
        import os
        import sys
        from pathlib import Path
        from types import SimpleNamespace
        root, home = map(Path, sys.argv[1:])
        sys.path.insert(0, str(root / "chain"))
        import shared_config
        import shared_steps
        os.environ["PR_CHAIN_CONFIG"] = str(shared_config.create_manifest(home / "parked-config", root, {
            "repo": {"slug": "fixture/example"}, "accounts": {"authors": ["author"]},
            "paths": {"work": str(home / "old-work")}, "land": {"mode": "batch"},
        }))
        loader = importlib.machinery.SourceFileLoader("parked", str(root / "bin/pr-chain"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        pc = importlib.util.module_from_spec(spec)
        loader.exec_module(pc)
        head = "a" * 40
        statuses = ("AWAIT-HUMAN", "WAITING-CI", "BATCH-READY", "LAND-STOPPED", "RESTING", "NEEDS-PERSON")
        authority = SimpleNamespace(read=lambda resource: None)
        rows = []
        pc.exclusion = lambda *args: None
        pc.batch_pr_reason = lambda *args: None
        for n, status in enumerate(statuses, 1):
            pc.state_path(n).write_text(json.dumps({"status": status, "head": head, "gate_head": head,
                                                   "rest_until": 9999999999}))
            row = {"number": n, "baseRefName": "main", "headRefName": f"branch-{n}", "headRefOid": head,
                   "isCrossRepository": False, "author": {"login": "author"}, "state": "OPEN"}
            rows.append(row)
            ctx = SimpleNamespace(pc=pc, shared=SimpleNamespace(authority=authority),
                                  external_entry="auto", external_context={})
            assert shared_steps._read_candidate_claim(ctx, "pr", n)[0] == "ready"
            assert not shared_steps._pr_is_candidate(ctx, row), status
            ctx.external_entry = "resume"
            assert shared_steps._pr_is_candidate(ctx, row) == (n <= 4), status
            print(status, "saved state recognized; no remote claim")
        pc.gh_client = lambda: SimpleNamespace(prs=lambda **kwargs: rows)
        # One member without a claim is left out alone (#464): it is not admitted, and its local BATCH-READY goes.
        members = pc._shared_batch_open_members(authority, {})
        assert not members, f"legacy batch save admitted without a shared claim: {members}"
        assert json.loads(pc.state_path(3).read_text()).get("status") != "BATCH-READY"
        print("BATCH-READY save without a shared claim is left out of the batch")
        """)
    result = run(["-c", script, str(ROOT), str(home)], env)
    assert result.returncode == 0, result.stderr
    print(result.stdout.strip())


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("KIT_", "PR_CHAIN_", "GH_", "GITHUB_", "XDG_"))}
        old = home / "pr-chain.toml"
        env.update(HOME=tmp, PR_CHAIN_CONFIG=str(old), PYTHONDONTWRITEBYTECODE="1")
        scratch = home / "scratch"
        scratch.mkdir()
        env["TMPDIR"] = str(scratch)
        fake = home / "bin"
        fake.mkdir()
        gh = fake / "gh"
        gh.write_text("#!/bin/sh\nexit 99\n")
        gh.chmod(0o755)
        env["PATH"] = str(fake) + os.pathsep + env["PATH"]
        old.write_text('[repo]\nslug = "owner/name"\n[paths]\nmodels_file = "models.json"\n')
        (home / "models.json").write_text(json.dumps({"review": "custom"}))
        (home / "profiles.json").write_text(json.dumps({"partial": {"fix": "custom-fix"}}))
        before = set(home.iterdir())
        result = run(["-c", PROBE, str(ROOT / "chain")], env)
        assert result.returncode == 0, result.stderr
        assert set(home.iterdir()) == before and not list(scratch.iterdir())
        print("legacy compatibility probe: ok")
        valid = old.read_text()
        old.write_text(valid + '[accounts]\nchecks = 4\n')
        result = run(["-c", PROBE, str(ROOT / "chain")], env)
        assert result.returncode != 0 and "accounts.checks" in result.stderr.strip().splitlines()[-1], result.stderr
        assert set(home.iterdir()) == before and not list(scratch.iterdir())
        print("invalid legacy probe: ok")
        result = run([str(ROOT / "bin/pr-chain-loop")], env)
        assert result.returncode != 0 and "accounts.checks" in result.stderr.strip().splitlines()[-1], result.stderr
        assert not (home / "config").exists() and not (home / "config-work").exists()
        print("invalid real start leaves no partial configuration: ok")
        old_work = home / "old-work"
        old_work.mkdir()
        (old_work / "saved").write_text("keep")
        (old_work / "exclude.txt").write_text("12 held by the maintainer\n")
        old.write_text(valid + f'work = "{old_work}"\n')
        # A service start (the loop) always says where the configuration went. The board probe is no service: it says so only
        # when it did the conversion, and either of the two can be the one (#818).
        said = first_starts(env)
        assert said["loop"] == 1 and said["board"] <= 1, said
        print("concurrent loop and board starts: ok")
        for order, board_says in ((("loop", "board"), 0), (("board", "loop"), 1)):
            install = home / f"{order[0]}-first"
            install.mkdir()
            (install / "pr-chain.toml").write_text('[repo]\nslug = "owner/name"\n')
            said = first_starts({**env, "HOME": str(install), "PR_CHAIN_CONFIG": str(install / "pr-chain.toml")}, order)
            assert said == {"loop": 1, "board": board_says}, (order, said)
        print("loop first and board first: ok")
        manifest = home / "config/config.json"
        assert manifest.is_file()
        settings = json.loads((manifest.parent / "settings.json").read_text())
        for field in ("work", "worktree_root"):
            folder = Path(settings["paths"][field])
            kept = ["exclude.txt"] if field == "work" else []  # the maintainer's holds move with the configuration
            assert folder.parent == home and folder.is_dir() and [f.name for f in folder.iterdir()] == kept
        assert (Path(settings["paths"]["work"]) / "exclude.txt").read_text() == "12 held by the maintainer\n"
        assert (old_work / "saved").read_text() == "keep"
        models = json.loads((manifest.parent / "models.json").read_text())
        assert models["role_models"]["review"] == "custom"
        assert models["profiles"]["partial"] == {
            "review": "custom", "fix": "custom-fix", "gate": "cmd:codex-luna-max", "ui": "cmd:codex-luna-max",
            "build": "cmd:codex-luna-max", "scout": "cmd:codex-luna-max", "redesign": "cmd:codex-luna-max",
            "escalate": "cmd:codex-luna-max", "addendum": "cmd:codex-luna-max",
        }, models
        print("partial model profile: ok")
        old.write_text("invalid TOML")
        result = run([str(ROOT / "bin/pr-chain-loop")], env)
        assert result.returncode == 0, result.stderr
        assert json.loads((manifest.parent / "models.json").read_text()) == models
        print("persistent one-time conversion: ok")
        result = run(["-c", PROBE, str(ROOT / "chain")], env)
        assert result.returncode == 0, result.stderr
        cli_probe = "from pr_chain_kit import updates; assert updates.default_config_path().name == 'config.json'; updates.set_enabled(True)"
        result = run(["-c", cli_probe], env)
        assert result.returncode == 0, result.stderr
        assert json.loads((manifest.parent / "settings.json").read_text())["updates"]["enabled"] is True
        print("updates use the migrated manifest: ok")
        test_parked_work(home, env)
        default_env = dict(env)
        del default_env["PR_CHAIN_CONFIG"]
        old_default = home / ".config/pr-chain/pr-chain.toml"
        old_default.parent.mkdir(parents=True)
        old_default.write_text('[repo]\nslug = "fixture/example"\n')
        # Import the real loop and stop it before its first scheduling lap.
        loop_start = textwrap.dedent("""\
            import importlib.machinery, importlib.util, sys
            loader = importlib.machinery.SourceFileLoader("legacy_loop", sys.argv[1])
            spec = importlib.util.spec_from_loader(loader.name, loader)
            loop = importlib.util.module_from_spec(spec)
            loader.exec_module(loop)
            assert loop.CONF.slug == "fixture/example"
            loop.STOP.touch()
            loop.main()
            """)
        result = run(["-c", loop_start, str(ROOT / "bin/pr-chain-loop")], default_env)
        assert result.returncode == 0, result.stderr
        assert "STOP file present; stopped" in result.stdout, result.stdout
        assert (old_default.parent / "config/config.json").is_file()
        print("default lookup and configured loop start: ok")
        env["PR_CHAIN_CONFIG"] = str(ROOT / "pr-chain.toml")
        before = set(ROOT.iterdir())

        def leftovers():
            """What a probe left in the kit folder. Other tests run beside this one and touch it: only the conversion's names count."""
            return sorted(item.name for item in set(ROOT.iterdir()) - before if item.name.startswith(("config", ".config")))
        # Exercise the same handler routes independently of the socket transport.
        handler_probe = BOARD_PROBE.split("class ProbeServer", 1)[0] + textwrap.dedent("""\
            import io
            for routes, content_type in ((('/', '/config', '/wiki', '/spend', '/prs', '/issues'), 'text/html'),
                                         (('/cache.js', '/actions.js', '/runs.js', '/repo.js'), 'text/javascript')):
                for route in routes:
                    handler = object.__new__(board.H)
                    handler.path = route
                    handler.wfile = io.BytesIO()
                    status, headers = [], {}
                    handler.send_response = status.append
                    handler.send_header = lambda key, value: headers.update({key: value})
                    handler.end_headers = lambda: None
                    handler.do_GET()
                    assert status == [200] and headers['Content-Type'].split(';')[0] == content_type, route
                    assert handler.wfile.getvalue(), route
            """)
        result = run(["-c", handler_probe, str(ROOT)], env)
        assert result.returncode == 0, result.stderr
        assert not leftovers() and not list(scratch.iterdir()), leftovers()
        print("legacy activation board import, ten handler routes and temporary cleanup: ok")
        result = run(["-c", BOARD_PROBE, str(ROOT)], env)
        assert not leftovers() and not list(scratch.iterdir()), leftovers()
        assert result.returncode == 0, result.stderr
        print("legacy board activation probe: ok")


if __name__ == "__main__":
    main()
