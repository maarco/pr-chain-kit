"""Fix rounds gate only their own additions, excluding changes merged from main."""
import fixture_config  # noqa: E402,I001
import atexit
import importlib.machinery
import importlib.util
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="fixer-ruff-"))
atexit.register(shutil.rmtree, TMP, True)
os.environ.update(PR_CHAIN_CONFIG=fixture_config.path(), KIT_WORK=str(TMP / "work"))
loader = importlib.machinery.SourceFileLoader("chain_issue_215", str(ROOT / "bin/pr-chain"))
chain = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(chain)


def git(wt, *args):
    return subprocess.run(["git", "-C", str(wt), "-c", "user.name=Test", "-c",
                           "user.email=test@example.invalid", *args], check=True,
                          text=True, capture_output=True).stdout.strip()


wt = TMP / "repo"
wt.mkdir()
git(wt, "init", "-q", "-b", "main")
(wt / "sample.py").write_text("print('base')\n")
git(wt, "add", ".")
git(wt, "commit", "-qm", "base")
main = git(wt, "rev-parse", "HEAD")
git(wt, "update-ref", "refs/remotes/origin/main", main)
git(wt, "checkout", "-qb", "pr")
(wt / "sample.py").write_text("print('old'); print('debt')\n")
git(wt, "commit", "-qam", "old PR violation")
old = git(wt, "rev-parse", "HEAD")
(wt / "sample.py").write_text("print('old'); print('debt')\nprint('clean')\n")
git(wt, "commit", "-qam", "clean fixer")
new = git(wt, "rev-parse", "HEAD")

# A deterministic Ruff executable reports E702 for each semicolon in the checked files.
fake = TMP / "ruff"
fake.write_text(f"#!{sys.executable}\n" + '''import json, pathlib, sys
findings = []
for name in sys.argv[4:]:
    path = pathlib.Path(name)
    for row, line in enumerate(path.read_text().splitlines(), 1):
        if ";" in line:
            findings.append({"filename": str(path), "location": {"row": row},
                             "code": "E702", "message": "multiple statements"})
print(json.dumps(findings))
''')
fake.chmod(0o755)
interpreter = TMP / "python"
interpreter.write_text(
    "#!/bin/sh\n"
    '[ "$1" = "-m" ] && [ "$2" = "ruff" ] || exit 2\n'
    "shift 2\n"
    f"exec {shlex.quote(str(fake))} \"$@\"\n"
)
interpreter.chmod(0o755)
chain.PY = str(interpreter)
report = TMP / "report"
report.mkdir()
(report / "fix-report.md").write_text("FIXED\n")
chain.wt_for = lambda _: wt
chain.drop_wt = lambda _: None
chain.ledger = lambda **_: None
chain.pr_info = lambda _: {"state": "OPEN", "isCrossRepository": False, "headRefName": "pr"}
chain.branch_head = lambda _: old
real_sh = chain.sh


def fake_sh(*args, **kwargs):
    if args[0] == "git" and "push" in args:
        return subprocess.CompletedProcess(args, 0, "", "")
    return real_sh(*args, **kwargs)


chain.sh = fake_sh
result = chain.fix(215, 1, "stub", TMP / "verdict", old, None, done_in=report)
assert result == (new, "pushed"), f"clean fixer rejected: {result}"
assert chain.ruff_added(wt, main, new, ["sample.py"]), "build must still catch prior PR violation"
print("test_issue_215_fixer_ruff: PASS")

# A new fixer violation still rejects the round.
(wt / "sample.py").write_text("print('old'); print('debt')\nprint('new'); print('bad')\n")
git(wt, "commit", "-qam", "bad fixer")
bad_head = git(wt, "rev-parse", "HEAD")
assert any("sample.py:2 E702" in item for item in chain.ruff_added(wt, new, bad_head, ["sample.py"]))

# A clean merge can add main's debt to the raw range without making it PR work.
git(wt, "checkout", "-q", "main")
(wt / "main.py").write_text("print('main'); print('debt')\n")
git(wt, "add", "main.py")
git(wt, "commit", "-qm", "main debt")
git(wt, "update-ref", "refs/remotes/origin/main", git(wt, "rev-parse", "HEAD"))
git(wt, "checkout", "-q", "pr")
git(wt, "merge", "-qm", "merge main", "main")
merged = git(wt, "rev-parse", "HEAD")
assert not chain.ruff_added(wt, bad_head, merged, ["main.py"]), "main's debt blamed on fixer"
assert not chain.ruff_added(wt, bad_head, merged, []), "empty change should pass"
print("test_issue_215_fixer_ruff edge cases: PASS")
