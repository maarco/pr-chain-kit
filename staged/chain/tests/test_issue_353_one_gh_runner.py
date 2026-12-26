"""#353: every gh process a pr-chain process starts goes through chain/github.py run(), so the per-account rate-limit
guard covers it. Scans every .py file and every script under bin/ and agent-kit/ for a call whose first argument is gh:
gh_bin(), config.gh_bin(), kit.gh_bin(), GH, the literal "gh", or a list that begins with one of them. That covers
subprocess and exec calls and wrappers such as sh("gh", ...) or run(GH, ...). Not traced: an argument list built in
another statement and passed in as a plain variable.
"""
import ast
import os
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
SKIP_PREFIXES = ("chain/tests/", "vendor/", "starter-pack/")  # tests, vendored code and starter kits are not product code
SKIP_FILES = {"chain/github.py", "chain/config.py"}  # github.py is the one runner; config.py defines gh_bin()
SCRIPT_PREFIXES = ("bin/", "agent-kit/")  # scripts here may have no .py suffix
ALLOW: set[str] = set()
# kit.gh_env reads a token with `gh auth token --user <account>`: a local keyring read that makes no GitHub request.
# It cannot go through github.run() because the guard is keyed by the identity this read produces.
TOKEN_READS = {"agent-kit/kit.py"}
# bin/pr-chain's sh() hands every gh call to github.run(); chain_steps and shared_steps call it through their context.
WRAPPER_CALLS = {
    "chain/chain_steps.py": 'pc.sh("gh"',
    "chain/shared_steps.py": 'ctx.pc.sh(\n            "gh"',
    "bin/pr-chain": 'sh("gh"',
}
NOT_GH = {"which", "print", "get", "getenv", "getattr", "setdefault", "startswith", "endswith"}  # take "gh" as text
SHELL_GH = re.compile(r"(?:^|[\s;&|(`])gh\s+(?:pr|api|issue|repo|release|auth|run)\b")


def _name(func):
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _is_gh(node):
    """gh itself: GH, the literal "gh", or a call to gh_bin() (also config.gh_bin() and kit.gh_bin())."""
    if isinstance(node, ast.Constant):
        return node.value == "gh"
    if isinstance(node, ast.Name):
        return node.id == "GH"
    if isinstance(node, ast.Call):
        return _name(node.func) == "gh_bin"
    return False


def _arg_list(node):
    """The list an argument list is built from: [gh] + args gives the list on the left."""
    while isinstance(node, ast.BinOp):
        node = node.left
    return node if isinstance(node, (ast.List, ast.Tuple)) else None


def _starts_with_gh(node):
    items = _arg_list(node)
    if items is not None:
        return bool(items.elts) and _is_gh(items.elts[0])
    return _is_gh(node)


def _words(node):
    """The literal words that follow gh in an argument list, e.g. ["auth", "token"] for gh auth token."""
    items = _arg_list(node)
    words = []
    for elt in (items.elts[1:] if items is not None else []):
        if not (isinstance(elt, ast.Constant) and isinstance(elt.value, str)):
            break
        words.append(elt.value)
    return words


def gh_starts(source):
    """[(line, words)] for each call in `source` that starts gh."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call) or _name(node.func) in NOT_GH:
            continue
        first = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "args"), None)
        if first is not None and _starts_with_gh(first):
            found.append((node.lineno, _words(first)))
    return sorted(found)


def selftest():
    """The detector itself: a scan that finds nothing must not pass by accident."""
    assert gh_starts('subprocess.run([gh_bin(), "pr", "list"], check=True)') == [(1, ["pr", "list"])]
    assert gh_starts('json.loads(subprocess.run(\n    ["gh", "pr", "view"],\n    capture_output=True).stdout)') == [(1, ["pr", "view"])]
    assert gh_starts('run(GH, "pr", "list")') == [(1, [])]
    assert gh_starts('os.execvp("gh", ["gh", "pr"])') == [(1, [])]
    assert gh_starts('subprocess.run([kit.gh_bin(), "auth", "token", "--user", account])') == [(1, ["auth", "token", "--user"])]
    assert gh_starts('github.run(["pr", "list"])') == []
    assert gh_starts('subprocess.run(["git", "status"])') == []
    assert gh_starts('subprocess.run(["ghost", "x"])') == []
    assert gh_starts('sh("gh", "pr", "view")') == [(1, [])]  # a helper that takes the command first (bin/pr-chain)
    assert gh_starts('shutil.which("gh") or "gh"') == []
    assert WRAPPER_CALLS.get("chain/shared_steps.py") == 'ctx.pc.sh(\n            "gh"'


def scan():
    """[(file, line, source text, words)] for every gh start in the scanned files."""
    rows = []
    for dirpath, dirs, files in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "__pycache__")
        for name in sorted(files):
            rel = pathlib.Path(dirpath, name).relative_to(ROOT).as_posix()
            if rel.startswith(SKIP_PREFIXES) or rel in SKIP_FILES:
                continue
            if not (rel.endswith(".py") or rel.startswith(SCRIPT_PREFIXES)):
                continue
            text = (ROOT / rel).read_text(errors="replace")
            lines = text.splitlines()
            try:
                found = gh_starts(text)
            except SyntaxError:  # a shell script: a gh command line is a start
                found = [(n, []) for n, line in enumerate(lines, 1) if SHELL_GH.search(line)]
            rows += [(rel, n, lines[n - 1].strip(), words,
                      "\n".join(lines[n - 1:n - 1 + len(WRAPPER_CALLS.get(rel, "").splitlines())]))
                     for n, words in found]
    return rows


selftest()
bad = []
for rel, line, text, words, callsite in scan():
    token_read = rel in TOKEN_READS and words[:2] == ["auth", "token"]
    wrapper = rel in WRAPPER_CALLS and WRAPPER_CALLS[rel] in callsite
    ok = rel in ALLOW or token_read or wrapper
    print(f"{'allowed' if ok else 'BAD'} {rel}:{line}: {text[:120]}")
    if not ok:
        bad.append(f"{rel}:{line}")
assert not bad, f"gh started outside chain/github.py run(): {bad}"
print("PASS: every gh start in the scanned files goes through github.run()")
