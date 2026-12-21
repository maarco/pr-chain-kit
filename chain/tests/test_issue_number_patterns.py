"""Issue numbers read from GitHub text are bounded. Python refuses int() on more than 4300 digits, so `#(\\d+)` plus int()
let one pull request body crash whatever read it; the same defect was filed file by file (#555, #560, #586)."""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UNBOUNDED = re.compile(r"(?:#|issue-)\(\\d\+\)")
fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


files = subprocess.run(["git", "-C", str(ROOT), "ls-files", "*.py", "bin"], check=True, capture_output=True, text=True).stdout.split()
found = [f"{f}:{n}" for f in files if "tests/" not in f
         for n, line in enumerate((ROOT / f).read_text(errors="replace").splitlines(), 1) if UNBOUNDED.search(line)]
check(r"no unbounded issue number pattern; write (\d{1,18})(?!\d)", found, [])

# json.loads raises a plain ValueError for such a number, which `except json.JSONDecodeError` lets through (#586).
narrow = [f"{f}:{n}" for f in files if "tests/" not in f
          for n, line in enumerate((ROOT / f).read_text(errors="replace").splitlines(), 1) if re.search(r"except\b.*JSONDecodeError", line)]
check("no handler catches only JSONDecodeError; catch ValueError", narrow, [])

bounded = re.compile(r"#(\d{1,18})(?!\d)")
check("a normal number still matches", bounded.findall("Fixes #54, refs #7."), ["54", "7"])
check("an oversized number is skipped, not cut short", bounded.findall("Fixes #54 and #" + "9" * 5000), ["54"])

print("\nFAILED: " + ", ".join(fails) if fails else "\nall issue number pattern checks passed")
sys.exit(1 if fails else 0)
