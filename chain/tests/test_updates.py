#!/usr/bin/env python3
"""Transactional update contract tests use temporary managed installs and synthetic release archives."""
import io
import multiprocessing
import os
import pathlib
import sys
import tarfile
import tempfile
import urllib.error

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from pr_chain_kit import updates
sys.path.insert(0, str(ROOT / "chain"))
import config as chain_config
assert chain_config.Cfg().updates_enabled is False, "automatic updates must default off"


def archive(version="0.2.0", *, complete=True, missing=None, without=None):
    files = {
        "pr_chain_kit/__init__.py": f'__version__ = "{version}"\n',
        "pr_chain_kit/cli.py": 'from pathlib import Path\nimport sys\nprint(Path(__file__).resolve().parent.parent)\n',
        "pr_chain_kit/updates.py": "# fixture\n",
        "pr-chain.toml": "[repo]\nslug = 'owner/name'\n",
        "bin/pr-chain": "#!/bin/sh\n",
        "bin/pr-chain-loop": "#!/bin/sh\n",
        "chain/board/config.html": "board fixture\n",
        "chain/board/wiki.html": "wiki fixture\n",
        "chain/board/spend.html": "spend fixture\n",
        "chain/board/prs.html": "prs fixture\n",
        "chain/board/issues.html": "issues fixture\n",
        "chain/board/actions.js": (ROOT / "chain/board/actions.js").read_text(),
        "chain/board/cache.js": (ROOT / "chain/board/cache.js").read_text(),
        "chain/board/runs.js": (ROOT / "chain/board/runs.js").read_text(),
        "chain/board/repo.js": (ROOT / "chain/board/repo.js").read_text(),
        "chain/board_actions.py": (ROOT / "chain/board_actions.py").read_text(),
        "chain/budgets.py": (ROOT / "chain" / "budgets.py").read_text(),
        "chain/config.py": """from pathlib import Path
class C:
 work=Path('/tmp'); models_file=Path('/dev/null'); board_config=''; checkout=Path('/tmp'); worktree_root=Path('/tmp'); slug=''
CFG=C(); CFG_PATH=Path('/dev/null'); CONFIGURED=True; PROMPTS_USER=Path('/tmp'); PROMPTS_BASE=Path('/tmp')
def ensure_standalone(): pass
def load_flow(): return {'limits': {'prs_at_once': {'value': 1}}}
def gh_bin(): return 'gh'
def prompt_names(): return []
def prompt_file(name): return Path('/tmp') / name
""",
        "chain/procs.py": (ROOT / "chain" / "procs.py").read_text(),
        "chain/shared_activity.py": (ROOT / "chain" / "shared_activity.py").read_text(),
        "chain/recovery.py": (ROOT / "chain" / "recovery.py").read_text(),
        "bin/pr-chain-board": (ROOT / "bin" / "pr-chain-board").read_text(),
        "chain/github.py": (ROOT / "chain" / "github.py").read_text(),  # the board imports it (#353)
        **{f"chain/{name}": (ROOT / "chain" / name).read_text()
           for name in ("atomic.py", "agent_mailbox.py", "agent_registry.py", "agent_scope.py", "agent_scope_exec.py", "controlled_agent.py", "agent_control_cli.py")},
    }
    if missing:
        del files[missing]
    if not complete:
        del files["bin/pr-chain-board"]
    if without:
        del files[without]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, value in files.items():
            data = value.encode()
            info = tarfile.TarInfo(f"maarco-pr-chain-kit-fixture/{name}")
            info.size = len(data)
            info.mode = 0o755 if name.startswith("bin/") else 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def fixture():
    base = pathlib.Path(tempfile.mkdtemp(prefix="pr-chain-updates-")).resolve()
    root = base / "managed"
    source = ROOT
    installed = updates.install(root, source, ROOT / "pr_chain_kit")
    assert installed == "v0.1.0"
    return base, root


def race_worker(root, release, barrier, calls):
    def fake_latest():
        with calls.get_lock():
            calls.value += 1
        return "v0.2.0", release
    updates.latest_release = fake_latest
    barrier.wait()
    updates.update(pathlib.Path(root))


def run_under_ascii_locale(code, config_path):
    """Run a child Python whose text encoding is ASCII (LANG=C, no UTF-8 mode), as an operator's shell may be."""
    env = dict(os.environ, LANG="C", LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0",
               PR_CHAIN_CONFIG=str(config_path))
    return __import__("subprocess").run([sys.executable, "-B", "-c", code, str(ROOT), str(config_path)],
                                        capture_output=True, env=env, timeout=60)


def check_utf8_config_under_ascii_locale():
    """An operator's UTF-8 comment in pr-chain.toml must not crash the managed loop, startup, or the CLI under an ASCII locale."""
    with tempfile.TemporaryDirectory() as tmp:
        cfg = pathlib.Path(tmp) / "pr-chain.toml"
        cfg.write_text("# opérateur\n[updates]\nenabled = true\n", encoding="utf-8")
        setup = "import sys\nsys.path.insert(0, sys.argv[1] + '/chain')\nimport config\n"
        loop = run_under_ascii_locale(setup + "from pathlib import Path\n"
                                      "config.CFG_PATH = Path(sys.argv[2])\nprint(config.updates_enabled())\n", cfg)
        assert loop.returncode == 0 and loop.stdout.strip() == b"True", ("loop check", loop.stdout + loop.stderr)
        startup = run_under_ascii_locale(setup + "config.configure_standalone()\nprint(config.CFG.updates_enabled)\n", cfg)
        assert startup.returncode == 0 and startup.stdout.strip() == b"True", ("startup load", startup.stdout + startup.stderr)
        cli = run_under_ascii_locale("import sys\nsys.path.insert(0, sys.argv[1])\nfrom pr_chain_kit import updates\n"
                                     "updates.set_enabled(False)\n", cfg)
        assert cli.returncode == 0 and cfg.read_text(encoding="utf-8") == "# opérateur\n[updates]\nenabled = false\n", \
            ("disable", cli.stderr)


def enable_edit(text, enabled=True):
    """Apply updates.set_enabled to a config holding `text`; return the file afterwards and the error, if any."""
    with tempfile.TemporaryDirectory() as tmp:
        cfg = pathlib.Path(tmp) / "pr-chain.toml"
        cfg.write_text(text, encoding="utf-8")
        old_config = os.environ.get("PR_CHAIN_CONFIG")
        os.environ["PR_CHAIN_CONFIG"] = str(cfg)
        error = None
        try:
            updates.set_enabled(enabled)
        except (OSError, ValueError) as exc:  # refusals are ValueErrors (TOML, encoding, or the guard); a bug is not
            error = exc
        finally:
            if old_config is None:
                os.environ.pop("PR_CHAIN_CONFIG", None)
            else:
                os.environ["PR_CHAIN_CONFIG"] = old_config
        return cfg.read_text(encoding="utf-8"), error


def check_enable_disable_edits():
    """Enable and disable change the setting in place for valid indented or commented [updates] TOML, never in another table."""
    import tomllib
    for text, enabled in [("[updates]\n  enabled = false\n", True), ("[updates]\n\tenabled = true\n", False),
                          ('["updates"]\nenabled = false\n', True),
                          ("  [updates]\n  enabled = false\n", True), ("[updates] # opt-in\nenabled = true\n", False),
                          ("  [updates]\n", True)]:
        out, error = enable_edit(text, enabled)
        assert error is None and tomllib.loads(out) == {"updates": {"enabled": enabled}}, (text, out, error)
    # An indented table after [updates] owns its keys: the setting goes into [updates], not into [other].
    out, error = enable_edit("[updates]\n  [other]\nenabled = 1\n")
    assert error is None and tomllib.loads(out) == {"updates": {"enabled": True}, "other": {"enabled": 1}}, (out, error)
    assert type(tomllib.loads(out)["other"]["enabled"]) is int, out
    # A header this editor does not recognise must make it refuse, never rewrite another table's key.
    text = '[updates]\n["a]b"]\nenabled = 1\n'
    out, error = enable_edit(text)
    assert error is not None and out == text, (out, error)


def main():
    with tarfile.open(fileobj=io.BytesIO(archive())) as release:
        release_files = release.getnames()
    assert (
        "maarco-pr-chain-kit-fixture/chain/procs.py" in release_files
    ), "update archive must include the board's imported procs module"
    base, root = fixture()
    # The installed entrypoint hands its arguments to the real CLI unchanged (python -c already leaves them in sys.argv[1:]).
    entry = __import__("subprocess").run([str(root / "bin" / "pr-chain"), "path"], capture_output=True, text=True, timeout=15)
    assert entry.returncode == 0 and pathlib.Path(entry.stdout.strip()).resolve() == (root / "current").resolve(), entry.stdout + entry.stderr
    cfg = base / "pr-chain.toml"
    cfg.write_text("[repo]\nslug='owner/project'\n\n[updates]\nenabled=false\n")
    prompt = base / "prompts" / "review.md"
    prompt.parent.mkdir()
    prompt.write_text("operator prompt\n")
    work = base / "work" / "runs.json"
    work.parent.mkdir()
    work.write_text("operator work\n")
    credentials = base / "credentials.json"
    credentials.write_text("operator credentials\n")
    service = base / "pr-chain.service"
    service.write_text("operator service definition\n")
    old_config = os.environ.get("PR_CHAIN_CONFIG")
    os.environ["PR_CHAIN_CONFIG"] = str(cfg)
    cfg.chmod(0o600)
    old = updates.status(root)["installed_version"]
    assert old == "v0.1.0"
    assert "enabled=false" in cfg.read_text().replace(" ", "")
    updates.set_enabled(True)
    assert "enabled=true" in cfg.read_text().replace(" ", "")
    updates.set_enabled(False)
    assert prompt.read_text() == "operator prompt\n" and work.read_text() == "operator work\n"
    assert credentials.read_text() == "operator credentials\n" and service.read_text() == "operator service definition\n"
    assert cfg.stat().st_mode & 0o777 == 0o600, "enabling updates must preserve private config permissions"
    assert updates.root_for(ROOT / "pr_chain_kit") is None, "an ordinary checkout is not managed"

    original_latest = updates.latest_release
    updates.latest_release = lambda: ("", b"")
    assert updates.update(root)["status"] == "no-release"

    updates.latest_release = lambda: (_ for _ in ()).throw(urllib.error.URLError("offline fixture"))
    failed = updates.update(root)
    assert failed["status"] == "error" and "offline fixture" in failed["error"]
    assert updates.status(root)["installed_version"] == old

    # Missing control modules must not replace a working installation.
    for module in updates.CONTROL_MODULES:
        updates.latest_release = lambda module=module: ("v0.2.0", archive(missing=f"chain/{module}"))
        assert updates.update(root)["status"] == "error"
        assert updates.status(root)["installed_version"] == old

    updates.latest_release = lambda: ("v0.2.0", archive(complete=False))
    failed_verify = updates.update(root)
    assert failed_verify["status"] == "error" and "missing" in failed_verify["error"]
    assert updates.status(root)["installed_version"] == old

    for missing in ("chain/board_actions.py", "chain/board/actions.js", "chain/board/cache.js"):
        updates.latest_release = lambda missing=missing: ("v0.2.0", archive(without=missing))
        failed_asset = updates.update(root)
        assert failed_asset["status"] == "error" and missing in failed_asset["error"], failed_asset
        assert updates.status(root)["installed_version"] == old

    updates.latest_release = lambda: ("v0.2.0", archive())
    real_validate = updates._validate
    def fail_new(root_arg, release, expected):
        if expected == "0.2.0":
            raise RuntimeError("post-activation verification fixture")
        return real_validate(root_arg, release, expected)
    updates._validate = fail_new
    failed_activate = updates.update(root)
    assert failed_activate["status"] == "error" and updates.status(root)["installed_version"] == old
    updates._validate = real_validate

    # A crash after the atomic pointer replacement leaves either complete release selected;
    # status recovers the actual target even if the completion record was not written.
    real_activate = updates._activate
    def interrupt_after_swap(root_arg, version):
        real_activate(root_arg, version)
        if version == "v0.2.0":
            raise KeyboardInterrupt()
    updates._activate = interrupt_after_swap
    updates.latest_release = lambda: ("v0.2.0", archive())
    try:
        updates.update(root)
    except KeyboardInterrupt:
        pass
    assert updates.status(root)["installed_version"] == "v0.2.0"
    updates._activate = real_activate

    # Two simultaneous loop processes can stage the same release; flock keeps current atomic and valid.
    base2, root2 = fixture()
    ctx = multiprocessing.get_context("fork")
    barrier = ctx.Barrier(2)
    calls = ctx.Value("i", 0)
    release = archive()
    workers = [ctx.Process(target=race_worker, args=(str(root2), release, barrier, calls)) for _ in range(2)]
    for p in workers: p.start()
    for p in workers: p.join(30)
    assert all(p.exitcode == 0 for p in workers), [p.exitcode for p in workers]
    assert updates.status(root2)["installed_version"] == "v0.2.0"
    assert (root2 / "current" / "bin" / "pr-chain-board").is_file()

    # The stable managed entrypoint is usable after activation and reports the current version.
    result = __import__("subprocess").run([str(root2 / "bin" / "pr-chain"), "path"],
                                          capture_output=True, text=True, timeout=15)
    assert result.returncode == 0 and pathlib.Path(result.stdout.strip()).resolve() == (root2 / "current").resolve(), result.stdout + result.stderr
    updates.latest_release = original_latest
    if old_config is None:
        os.environ.pop("PR_CHAIN_CONFIG", None)
    else:
        os.environ["PR_CHAIN_CONFIG"] = old_config
    check_utf8_config_under_ascii_locale()
    check_enable_disable_edits()
    print("updates: install/default-off/no-release/offline/verification rollback/interrupted activation/race/data preservation: ok")


if __name__ == "__main__":
    main()
