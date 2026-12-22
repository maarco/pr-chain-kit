"""README must explain the commands that start the issue path (#573)."""
import pathlib
import re

root = pathlib.Path(__file__).resolve().parents[2]
readme = (root / "README.md").read_text()
issues = re.search(r"^## Issues\n(.*?)(?=^## |\Z)", readme, re.DOTALL | re.MULTILINE)
assert issues is not None, "README must have an Issues section"
missing = [command for command in ("pr-chain auto", "pr-chain issue", "pr-chain scout")
           if command not in issues.group(1)]
assert not missing, f"README Issues section is missing commands: {missing}"
