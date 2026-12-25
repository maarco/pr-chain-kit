"""Text that agents and contributors read must be true, said once and small. Prose cannot check itself, so this does:

1. No placeholder in a prompt is left with one brace: `{WT}` reaches the agent as written.
2. Every relative link and every repo path named in a Markdown file exists.
3. No second copy of a prompt is tracked.
4. The kit's prompts name no issue number or instruction file of one project.
5. A prompt that embeds the field guide does not repeat its sentences.
6. Each brief stays under its current size. Measured on two real tasks at the shipped effort, shorter build and review briefs did worse,
   so the text stays; growing it needs a measurement too.
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROMPTS = ROOT / "chain/prompts"
fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


tracked = set(subprocess.run(["git", "-C", str(ROOT), "ls-files"], check=True, capture_output=True, text=True).stdout.split())
tracked = {f for f in tracked if (ROOT / f).exists()}
docs = {f: (ROOT / f).read_text() for f in sorted(tracked) if f.endswith(".md") and not f.startswith("changes/") and f != "CHANGELOG.md"}
prompts = {p.name: p.read_text() for p in sorted(PROMPTS.glob("*.md"))}


def line(text, at):
    return text.count("\n", 0, at) + 1


# 1
check("no single-brace placeholder", [f"{n}:{line(t, m.start())}" for n, t in prompts.items()
                                      for m in re.finditer(r"(?<!\{)\{[A-Z_]+\}(?!\})", t)], [])

# 2. Files a repository adopting the starter pack creates itself.
ADOPTER = {".github/pr-gates.toml"}
PATH = re.compile(r"(?<![\w/{}.<-])((?:chain|bin|docs|starter-pack|agent-kit|pr_chain_kit|examples|tests|\.github|scripts)/[\w./-]+\.(?:py|md|json|yml|toml|mjs|sh))\b")
dead = []
for f, t in docs.items():
    here = (ROOT / f).parent
    for m in re.finditer(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", t):
        if not re.match(r"[a-z]+:", m[1]) and not (here / m[1]).exists():
            dead.append(f"{f}:{line(t, m.start())} {m[1]}")
    for m in PATH.finditer(t):
        p = m[1]
        if p not in tracked and p not in ADOPTER and "starter-pack/" + p not in tracked and not (here / p).exists():
            dead.append(f"{f}:{line(t, m.start())} {p}")
check("every link and path in the docs exists", dead, [])

# 3
check("no second copy of a prompt", sorted(f for f in docs if not f.startswith("chain/prompts/") and Path(f).name in prompts), [])

# 4
check("prompts name no single project's issue or file", [f"{n}:{line(t, m.start())} {m[0]}" for n, t in prompts.items()
                                                         for m in re.finditer(r"#\d{2,}\b|\bCLAUDE\.md\b", t)], [])


# 5
def runs(text, size=12):
    words = re.sub(r"[^a-z0-9 ]", "", " ".join(text.lower().split())).split()
    return {" ".join(words[i:i + size]) for i in range(len(words) - size + 1)}


guide = runs(prompts["field-guide.md"])
check("no prompt repeats the field guide it embeds", {n: sorted(runs(t) & guide)[:1] for n, t in prompts.items()
                                                      if "{{GUIDE}}" in t and runs(t) & guide}, {})

# 6. Bytes before the project's own section is added. Raise a limit only with a measurement that the added text helps.
# review, fix and redesign went up by 300 to 400 for #697, without a measurement: a weakened required check had passed review and audit.
LIMITS = {"build.md": 11700, "review.md": 15000, "fix.md": 12800, "redesign.md": 11800, "ui-review.md": 18000}
sizes = {n: len(prompts[n].replace("{{GUIDE}}", prompts["field-guide.md"]).encode()) for n in LIMITS}
check("each brief is under its size limit", {n: s for n, s in sizes.items() if s > LIMITS[n]}, {})

print("\nFAILED: " + ", ".join(fails) if fails else "\nall agent text checks passed")
sys.exit(1 if fails else 0)
