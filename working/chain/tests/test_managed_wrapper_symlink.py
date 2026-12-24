"""Issue #285: the managed install's bin/pr-chain wrapper must find its release when it is run through a symlink.

Installs a managed root into a temp dir, then runs `path` through the wrapper directly, through an absolute symlink,
a relative symlink, and a two-hop symlink chain. Each run must exit 0 and print the release that <root>/current
resolves to. Stub-only: a local install and local subprocesses; no network, no gh, no agents.
"""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
updates = __import__("pr_chain_kit.updates", fromlist=["updates"])

fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


def run_path(label, entry, base, want):
    """Run `<entry> path` from a directory that holds no pr_chain_kit, so only the wrapper can find the release."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update(PYTHON=sys.executable, HOME=str(base / "home"))
    proc = subprocess.run([str(entry), "path"], cwd=str(base), env=env, capture_output=True, text=True, timeout=60,
                          check=False)
    out = proc.stdout.strip()
    got = (proc.returncode, str(pathlib.Path(out).resolve()) if proc.returncode == 0 and out else "")
    check(f"{label}: exits 0 and prints the managed release", got, (0, want))
    if proc.returncode:
        print("     stderr: " + (proc.stderr.strip().splitlines() or ["(empty)"])[-1])


def run_with_bsd_utilities(wrapper, base, want):
    """Exercise the wrapper with BSD-style tools that do not accept GNU's `--` option delimiter."""
    tools = base / "bsd-tools"
    tools.mkdir()
    for name in ("dirname", "readlink"):
        tool = tools / name
        tool.write_text("#!/bin/sh\n"
                        "if [ \"$1\" = -- ]; then echo '" + name + ": illegal option -- -' >&2; exit 1; fi\n"
                        "exec /usr/bin/" + name + " \"$@\"\n")
        tool.chmod(0o755)
    alias = base / "bsd-alias"
    os.symlink(str(wrapper), str(alias))
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update(PYTHON=sys.executable, HOME=str(base / "home"), PATH=str(tools) + os.pathsep + os.environ["PATH"])
    proc = subprocess.run([str(alias), "path"], cwd=str(base), env=env, capture_output=True, text=True, timeout=60,
                          check=False)
    out = proc.stdout.strip()
    got = (proc.returncode, str(pathlib.Path(out).resolve()) if proc.returncode == 0 and out else "")
    check("BSD-style dirname/readlink options: managed path resolves", got, (0, want))
    if proc.returncode:
        print("     stderr: " + (proc.stderr.strip().splitlines() or ["(empty)"])[-1])


def main():
    base = pathlib.Path(tempfile.mkdtemp(prefix="pr-chain-wrapper-symlink-")).resolve()
    try:
        (base / "home").mkdir()
        root = base / "managed"
        updates.install(root, ROOT, ROOT / "pr_chain_kit")
        wrapper = root / "bin" / "pr-chain"
        want = str((root / "current").resolve())

        run_path("direct invocation", wrapper, base, want)

        absolute = base / "abs" / "pr-chain"
        absolute.parent.mkdir()
        os.symlink(str(wrapper), str(absolute))
        run_path("absolute symlink", absolute, base, want)

        relative = base / "rel" / "pr-chain"
        relative.parent.mkdir()
        os.symlink(os.path.relpath(str(wrapper), str(relative.parent)), str(relative))
        run_path("relative symlink", relative, base, want)

        chained = base / "hop" / "pr-chain"  # chained -> absolute -> wrapper
        chained.parent.mkdir()
        os.symlink(str(absolute), str(chained))
        run_path("two-hop symlink chain", chained, base, want)

        run_with_bsd_utilities(wrapper, base, want)
    finally:
        shutil.rmtree(base, ignore_errors=True)

    print("\nFAILED: " + ", ".join(fails) if fails else "\nall managed wrapper symlink checks passed")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
