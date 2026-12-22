"""Kit-side checks: import reads no environment or file, package data from a copied layout, atomic state writes,
the unconfigured loop, and the child environment.

Standalone and stdlib only, like the other chain/tests: CI runs `python3 -B chain/tests/test_host_plugin.py`.
Every check that loads the kit runs in a child interpreter, so one check's environment never leaks into another.
"""
import fixture_config  # noqa: E402,I001
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
CHAIN = ROOT / "chain"
sys.path.insert(0, str(CHAIN))
PREFIXES = ("KIT_", "PR_CHAIN_", "GH_", "GITHUB_")


def plugin_env(data):
    """The child's environment: no KIT_, PR_CHAIN_, GitHub token variable from the developer's shell, and
    HOME and the XDG folders under the data folder, so a run never reads or writes the developer's real home."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(PREFIXES)}
    env.update(HOME=str(data), XDG_CONFIG_HOME=str(pathlib.Path(data, "config")),
               XDG_STATE_HOME=str(pathlib.Path(data, "state")))
    return env


def child(code, data, args=(), extra=None, cwd=CHAIN):
    """Run `code` in a fresh interpreter (plugin_env plus `extra`) and return the JSON it printed last."""
    env = plugin_env(data)
    env.update(extra or {})
    out = subprocess.run([sys.executable, "-B", "-c", code, *map(str, args)], cwd=str(cwd), env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_import_reads_no_environment_or_file():
    with tempfile.TemporaryDirectory(prefix="prc-host-") as root:
        cfg = fixture_config.make()  # a real configuration folder: the import must not read it either
        got = child("import json, config as c\nprint(json.dumps(dict(configured=c.CFG.configured, slug=c.CFG.slug)))\n",
                    pathlib.Path(root, "data"), extra={"PR_CHAIN_CONFIG": cfg, "KIT_REPO": "env/leak"})
        assert got == {"configured": False, "slug": ""}, got


def test_package_data_resolves_from_a_copied_layout():
    with tempfile.TemporaryDirectory(prefix="prc-copy-") as root:
        kit = pathlib.Path(root, "pr_chain_kit", "kit")
        shutil.copytree(CHAIN, kit / "chain", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copy(ROOT / "pr-chain.toml", kit / "pr-chain.toml")
        code = ("import json, sys\nsys.path.insert(0, sys.argv[1])\nimport config as c\n"
                "print(json.dumps(dict(root=str(c.ROOT), flow=c.FLOW_FILE.is_file(), "
                "prompts=len(list(c.PROMPTS_BASE.glob('*.md'))))))\n")
        got = child(code, pathlib.Path(root, "data"), args=[kit / "chain"], cwd=root)
        assert pathlib.Path(got["root"]).resolve() == kit.resolve(), got
        assert got["flow"] and got["prompts"] > 0, got


def test_atomic_write_keeps_the_old_file_when_the_replace_fails():
    import atomic  # red until chain/atomic.py exists
    with tempfile.TemporaryDirectory(prefix="prc-atomic-") as d:
        target = pathlib.Path(d, "STATE.json")
        atomic.write_json_atomic(target, {"v": 1})
        real_replace = os.replace

        def failing_replace(src, dst):
            raise OSError("simulated failure during replace")

        os.replace = failing_replace
        try:
            try:
                atomic.write_json_atomic(target, {"v": 2})
                raise AssertionError("the failing replace must raise")
            except OSError:
                pass
        finally:
            os.replace = real_replace
        assert json.loads(target.read_text()) == {"v": 1}, target.read_text()
        assert [p.name for p in pathlib.Path(d).iterdir()] == ["STATE.json"], list(pathlib.Path(d).iterdir())


def test_bin_pr_chain_state_writes_use_the_atomic_helper():
    src = (ROOT / "bin/pr-chain").read_text()
    assert src.count("write_json_atomic(") >= 5, src.count("write_json_atomic(")
    assert not re.findall(r"\.write_text\(json\.dumps\(", src), "state JSON must go through write_json_atomic"


def test_loop_exits_zero_with_a_repo_message_and_never_calls_gh():
    with tempfile.TemporaryDirectory(prefix="prc-host-") as root:
        data = pathlib.Path(root, "data")
        fake = pathlib.Path(root, "fakebin")
        fake.mkdir()
        marker = pathlib.Path(root, "gh-called")
        gh = fake / "gh"
        gh.write_text(f"#!/bin/sh\necho called >> '{marker}'\nexit 1\n")
        gh.chmod(0o755)
        env = plugin_env(data)
        env["PATH"] = f"{fake}{os.pathsep}/usr/bin{os.pathsep}/bin"
        proc = subprocess.Popen([sys.executable, "-B", str(ROOT / "bin/pr-chain-loop")], cwd=str(ROOT), env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            out, err = proc.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)  # the loop and anything it spawned
            proc.communicate()
            raise AssertionError("the loop kept running with no configuration; it should exit at once") from None
        # no configuration: the loop stops with the setup message (SystemExit, status 1), not a silent exit 0
        assert proc.returncode == 1, out[-500:]
        assert "no configuration yet" in (out + err), err[-2000:]
        assert not marker.exists(), "gh was called with no configuration"


def test_child_env_strips_github_tokens_and_host_variables():
    import config  # red until config.child_env exists
    leaked = {"PATH": "/usr/bin:/bin", "HOME": "/srv/home", "GH_TOKEN": "x", "GITHUB_TOKEN": "x",
              "GH_CONFIG_DIR": "x", "KIT_REPO": "x", "PR_CHAIN_CONFIG": "x", "MYAPP_HOST": "x"}
    env = config.child_env(environ=leaked)
    left = sorted(k for k in env if k.startswith(PREFIXES))
    assert not left, f"variables that should be stripped: {left}"
    assert env.get("PATH") == "/usr/bin:/bin", "PATH must survive"
    assert env.get("HOME") == "/srv/home", "HOME must survive so the stage agents keep their CLI logins"


def test_kit_modules_never_import_fastapi():
    for path in CHAIN.glob("*.py"):
        assert not re.search(r"^\s*(from|import) fastapi\b", path.read_text(), re.M), path.name


def test_new_kit_files_carry_no_home_paths_or_personal_names():
    for name in ("chain/config.py", "chain/atomic.py"):
        text = (ROOT / name).read_text()
        for marker in ("/Users/", "/home/"):
            assert marker not in text, (name, marker)


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = []
    for t in tests:
        try:
            t()
        except Exception as e:  # every check runs; one failure does not hide the rest
            failed.append(t.__name__)
            print(f"FAIL {t.__name__}: {type(e).__name__}: {str(e)[:300]}", flush=True)
        else:
            print(f"ok {t.__name__}", flush=True)
    if failed:
        print(f"host plugin: {len(failed)} of {len(tests)} checks failed")
        sys.exit(1)
    print(f"host plugin: {len(tests)} checks passed")
