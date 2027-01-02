#!/usr/bin/env python3
"""Transactional update contract tests use temporary managed installs and synthetic release archives."""
import io
import json
import multiprocessing
import os
import pathlib
import sys
import tarfile
import tempfile
import urllib.error

import fixture_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from pr_chain_kit import updates
sys.path.insert(0, str(ROOT / "chain"))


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
        "chain/shared_config.py": (ROOT / "chain" / "shared_config.py").read_text(),  # the release probe builds the config folder
        "chain/doctor_report.py": (ROOT / "chain" / "doctor_report.py").read_text(),
        "chain/issue_branches.py": (ROOT / "chain" / "issue_branches.py").read_text(),
        **{f"chain/{name}": (ROOT / "chain" / name).read_text() for name in ("flow.json", "models.json", "commands.json", "profiles.json")},
        **{f"docs/specs/github-coordination/proposed/{name}.json": (ROOT / "docs/specs/github-coordination/proposed" / f"{name}.json").read_text()
           for name in ("approval", "environments", "github", "security", "workflow")},
        **{f"chain/prompts/{path.name}": path.read_text() for path in sorted((ROOT / "chain" / "prompts").glob("*.md"))},
        **{f"chain/{name}": (ROOT / "chain" / name).read_text()
           for name in ("atomic.py", "agent_mailbox.py", "agent_registry.py", "agent_scope.py", "agent_scope_exec.py", "controlled_agent.py", "agent_control_cli.py", "shared_authority.py")},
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


def _check_slow_release_validation(*, single_slow_page=False):
    with tempfile.TemporaryDirectory(prefix="pr-chain-slow-release-") as name:
        base = pathlib.Path(name)
        release = base / "release"
        root = base / "managed"
        for directory in ("pr_chain_kit", "bin", "chain/board"):
            (release / directory).mkdir(parents=True, exist_ok=True)
        (release / "chain/doctor_report.py").write_text(
            (ROOT / "chain/doctor_report.py").read_text(encoding="utf-8"), encoding="utf-8"
        )
        (release / "pr_chain_kit/__init__.py").write_text('__version__ = "0.2.0"\n')
        (release / "pr_chain_kit/cli.py").write_text(
            "from pathlib import Path\nprint(Path(__file__).resolve().parent.parent)\n"
        )
        (release / "pr-chain.toml").write_text("[repo]\nslug = 'owner/name'\n")
        for name in ("pr-chain", "pr-chain-loop"):
            (release / "bin" / name).write_text("#!/bin/sh\n")
        for name in ("config.html", "actions.js", "cache.js", "runs.js", "repo.js"):
            (release / "chain/board" / name).write_text("asset\n")
        (release / "chain/board_actions.py").write_text("\n")
        for name in updates.CONTROL_MODULES:
            (release / "chain" / name).write_text("\n")
        delay = "4.0 if self.path == '/' else 0.01" if single_slow_page else "1.6"
        (release / "bin/pr-chain-board").write_text(
            'from http.server import BaseHTTPRequestHandler\n'
            'import time\n'
            'class H(BaseHTTPRequestHandler):\n'
            ' def do_GET(self):\n'
            f'  time.sleep({delay})\n'
            '  self.send_response(200)\n'
            '  self.send_header("Content-Type", "text/javascript" if self.path.endswith(".js") else "text/html")\n'
            '  self.end_headers()\n'
            '  self.wfile.write(b"ok")\n'
        )
        root.mkdir()
        (root / "current").symlink_to(release)
        config = base / "config.json"
        config.write_text("{}")
        old_config = os.environ.get("PR_CHAIN_CONFIG")
        os.environ["PR_CHAIN_CONFIG"] = str(config)
        try:
            updates._validate(root, release, "0.2.0")
        finally:
            if old_config is None:
                os.environ.pop("PR_CHAIN_CONFIG", None)
            else:
                os.environ["PR_CHAIN_CONFIG"] = old_config


def race_worker(root, release, barrier, calls):
    def fake_latest():
        with calls.get_lock():
            calls.value += 1
        return "v0.2.0", release
    updates.latest_release = fake_latest
    barrier.wait()
    updates.update(pathlib.Path(root))


def test_slow_release_probe_timeout():
    import subprocess

    with tempfile.TemporaryDirectory(prefix="pr-chain-release-probe-") as directory:
        root = pathlib.Path(directory)
        release = root / "releases" / "v0.2.0"
        release.mkdir(parents=True)
        (root / "current").symlink_to(pathlib.Path("releases") / "v0.2.0")
        real_validate_files = updates._validate_files
        real_run = updates.subprocess.run
        real_config_path = updates.default_config_path
        observed_timeouts = []

        def run_slow_probe(command, *, timeout, **kwargs):
            observed_timeouts.append(timeout)
            if timeout < 59:
                raise subprocess.TimeoutExpired(command, timeout)
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        updates._validate_files = lambda *_args: None
        updates.subprocess.run = run_slow_probe
        updates.default_config_path = lambda: root / "missing-config.json"
        try:
            updates._validate(root, release, "0.2.0")
        finally:
            updates._validate_files = real_validate_files
            updates.subprocess.run = real_run
            updates.default_config_path = real_config_path
        assert observed_timeouts == [60], observed_timeouts


def _run_tests():
    test_slow_release_probe_timeout()

    import config as chain_config
    assert chain_config.Cfg().updates_enabled is False, "automatic updates must default off"

    with tarfile.open(fileobj=io.BytesIO(archive())) as release:
        release_files = release.getnames()
    assert "issue_branches.py" in updates.CONTROL_MODULES, "update validation must require the shared branch classifier"
    assert (
        "maarco-pr-chain-kit-fixture/chain/procs.py" in release_files
    ), "update archive must include the board's imported procs module"
    base, root = fixture()
    # The installed entrypoint hands its arguments to the real CLI unchanged (python -c already leaves them in sys.argv[1:]).
    entry = __import__("subprocess").run([str(root / "bin" / "pr-chain"), "path"], capture_output=True, text=True, timeout=120)
    assert entry.returncode == 0 and pathlib.Path(entry.stdout.strip()).resolve() == (root / "current").resolve(), entry.stdout + entry.stderr
    cfg = pathlib.Path(fixture_config.make({"repo": {"slug": "owner/project"}, "updates": {"enabled": False}}))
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
    settings_file = cfg.parent / "settings.json"
    assert json.loads(settings_file.read_text())["updates"]["enabled"] is False
    updates.set_enabled(True)
    assert json.loads(settings_file.read_text())["updates"]["enabled"] is True
    updates.set_enabled(False)
    assert prompt.read_text() == "operator prompt\n" and work.read_text() == "operator work\n"
    assert credentials.read_text() == "operator credentials\n" and service.read_text() == "operator service definition\n"
    assert settings_file.stat().st_mode & 0o777 == 0o600, "enabling updates must preserve private config permissions"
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

    for missing in (
        "chain/board_actions.py", "chain/board/actions.js", "chain/board/cache.js", "chain/doctor_report.py"
    ):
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
    for p in workers:
        p.join(120)
    assert all(p.exitcode == 0 for p in workers), [p.exitcode for p in workers]
    assert updates.status(root2)["installed_version"] == "v0.2.0"
    assert (root2 / "current" / "bin" / "pr-chain-board").is_file()

    # The stable managed entrypoint is usable after activation and reports the current version.
    result = __import__("subprocess").run([str(root2 / "bin" / "pr-chain"), "path"],
                                          capture_output=True, text=True, timeout=120)
    assert result.returncode == 0 and pathlib.Path(result.stdout.strip()).resolve() == (root2 / "current").resolve(), result.stdout + result.stderr
    _check_slow_release_validation()
    _check_slow_release_validation(single_slow_page=True)
    print("updates: slow responsive release validation passes: ok")
    updates.latest_release = original_latest
    if old_config is None:
        os.environ.pop("PR_CHAIN_CONFIG", None)
    else:
        os.environ["PR_CHAIN_CONFIG"] = old_config
    print("updates: install/default-off/no-release/offline/verification rollback/interrupted activation/race/data preservation/slow-host release probe: ok")


def main():
    old_config_home = os.environ.get("XDG_CONFIG_HOME")
    with tempfile.TemporaryDirectory(prefix="pr-chain-test-config-") as config_home:
        os.environ["XDG_CONFIG_HOME"] = config_home
        try:
            _run_tests()
        finally:
            if old_config_home is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = old_config_home


if __name__ == "__main__":
    main()
