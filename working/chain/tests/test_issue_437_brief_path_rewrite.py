"""#437: a host path in an isolated worker's brief is rewritten even when punctuation follows it."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from chain.shared_worker import isolated_command  # noqa: E402

env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
with tempfile.TemporaryDirectory(prefix="brief-rewrite-437-") as temp:
    root = Path(temp).resolve()
    wt, out = root / "wt" / "issue-433", root / "work" / "issues" / "433"
    wt.mkdir(parents=True)
    out.mkdir(parents=True)
    for args in (["init", "-q", "-b", "main"], ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
                                                 "commit", "-q", "--allow-empty", "-m", "base"]):
        subprocess.run(["git", "-C", str(wt), *args], check=True, env=env)
    sandbox = isolated_command(["true"], wt, {}, writable_paths=(out,), cwd=wt,
                               workspace_writable=True, backend="host")
    try:
        copy, report = str(sandbox.workspace_root), sandbox.rewrite(str(out))
        assert copy != str(wt) and report != str(out), (copy, report)
        cases = {
            f"Worktree {wt}, branch fix/issue-433-x": f"Worktree {copy}, branch fix/issue-433-x",
            f"- `{wt}` is your own": f"- `{copy}` is your own",
            f"Write {out}/build-report.md.": f"Write {report}/build-report.md.",
            f"Work in {wt}.": f"Work in {copy}.",
            f"(see {wt})": f"(see {copy})",
            f"{wt};": f"{copy};",
            f"{wt}": copy,
            f"{wt}/CONTRIBUTING.md": f"{copy}/CONTRIBUTING.md",
            # A longer name that only starts with a mounted path is a different path: left alone.
            f"{wt}0": f"{wt}0",
            f"{wt}-preflight": f"{wt}-preflight",
            f"{wt}.old123": f"{wt}.old123",
            f"{wt}_x": f"{wt}_x",
            **{f"{wt}{c}x": f"{wt}{c}x" for c in "+@%=~"},
            **{f"{wt}.{c}x": f"{wt}.{c}x" for c in "+@%=~"},
        }
        for given, expected in cases.items():
            got = sandbox.rewrite(given)
            assert got == expected, f"rewrite({given!r}) = {got!r}, expected {expected!r}"
    finally:
        sandbox.close()
print("ok")
