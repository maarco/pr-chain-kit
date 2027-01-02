"""New features must be documented. Two rules, no gh, no agents:

1. Every `pr-chain` subcommand, every pr-chain.toml section and every key chain/config.py reads appears in README.md or
   docs/OPERATOR.md.
2. A change that adds a feature (a changes/<issue>.added.md fragment) also changes a doc: README.md, docs/ or the board
   wiki. The diff is taken against the PR's base (GITHUB_BASE_REF in CI, else origin/main); with no base it is skipped.
"""
import ast
import os
import pathlib
import re
import subprocess
import sys

root = pathlib.Path(__file__).resolve().parents[2]
docs = (root / "README.md").read_text() + (root / "docs/OPERATOR.md").read_text()
fails = []
def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)

# ---- rule 1: the reference covers what the code offers
cli = (root / "bin/pr-chain").read_text()
cmds = set(re.findall(r'add_parser\("([a-z-]+)"', cli))
wrapper = ast.parse((root / "pr_chain_kit/cli.py").read_text())
usage = next(ast.literal_eval(node.value) for node in wrapper.body if isinstance(node, ast.Assign)
             and any(isinstance(target, ast.Name) and target.id == "USAGE" for target in node.targets))
cmds |= set(re.findall(r"^  ([a-z][a-z-]+)\b", usage, re.MULTILINE))
for group in re.findall(r'for name in \(([^)]*)\)', cli):
    cmds |= set(re.findall(r'"([a-z-]+)"', group))
check("found the pr-chain subcommands", len(cmds) >= 10, True)
check("every pr-chain subcommand is documented", sorted(c for c in cmds if not re.search(rf"pr-chain {c}\b", docs)), [])

cfg = (root / "chain/config.py").read_text()
load = cfg[cfg.index("    def load("):cfg.index("\nCFG = ")]
sections = set(re.findall(r'data\.get\("([a-z_]+)"', load))
check("found the config sections", len(sections) >= 10, True)
check("every config section is documented", sorted(s for s in sections if f"[{s}]" not in docs), [])
check("dependency config is documented",
      [name for name in ("[dependencies]", "`land_policy`", "`human_paths_regex`") if name not in docs], [])
# Config helpers can read fresh values outside Cfg.load(), so scan the whole module.
keys = set(re.findall(r'\b(?!data\b|env\b|state\b)[a-z_]+(?:\.get\(|\[)"([a-z_]+)"', cfg))
sandbox_profiles = next(node for node in ast.parse(cfg).body
                        if isinstance(node, ast.FunctionDef) and node.name == "_sandbox_profiles")
profile_fields = next(ast.literal_eval(node.value) for node in sandbox_profiles.body
                      if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == "fields" for target in node.targets))
keys.update(profile_fields)
check("found the config keys", len(keys) >= 30, True)
check("every config key is documented", sorted(k for k in keys if not re.search(rf"`{k}`", docs)), [])
budget_tables = ("sizes", "tags", "overrides")
check("every issue budget table is documented",
      sorted(name for name in budget_tables if not re.search(rf"`{name}`", docs)), [])

# ---- rule 2: a feature fragment comes with a doc change
DOC = re.compile(r"^(README\.md|docs/.+|chain/board/wiki\.html)$")
def changed_files():
    base = os.environ.get("GITHUB_BASE_REF") or "main"
    for ref in (f"origin/{base}", base):
        if subprocess.run(["git", "-C", str(root), "rev-parse", "-q", "--verify", ref + "^{commit}"],
                          check=False, capture_output=True).returncode == 0:
            out = subprocess.run(["git", "-C", str(root), "diff", "--name-only", "--diff-filter=AMR", f"{ref}...HEAD"],
                                 check=False, capture_output=True, text=True)
            return out.stdout.split() if out.returncode == 0 else None
    return None

def feature_without_docs(files):
    added = [f for f in files if re.fullmatch(r"changes/[^/]+\.added\.md", f)]
    return added if added and not any(DOC.match(f) for f in files) else []

check("rule: a feature fragment with no doc change fails", feature_without_docs(["changes/9.added.md", "bin/pr-chain"]),
      ["changes/9.added.md"])
check("rule: a feature fragment with an OPERATOR change passes", feature_without_docs(["changes/9.added.md", "docs/OPERATOR.md"]), [])
check("rule: a feature fragment with a wiki change passes", feature_without_docs(["changes/9.added.md", "chain/board/wiki.html"]), [])
check("rule: a fix fragment needs no doc change", feature_without_docs(["changes/9.fixed.md", "bin/pr-chain"]), [])
files = changed_files()
if files is None:
    print("skip this change's feature docs: no base branch to diff against")
else:
    check("this change documents the features it adds", feature_without_docs(files), [])

print("\nFAILED: " + ", ".join(fails) if fails else "\nall docs coverage checks passed")
sys.exit(1 if fails else 0)
