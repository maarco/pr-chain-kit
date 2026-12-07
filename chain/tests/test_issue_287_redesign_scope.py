"""#287: redesign cannot drop a capability required by the linked issue."""
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
PROMPT = (KIT / "chain" / "prompts" / "redesign.md").read_text()

assert "Never cut a capability the linked issue's acceptance list" in PROMPT
assert "({{DIR}}/issues.md) requires" in PROMPT
assert "commit nothing and end `BLOCKED scope cut would drop required acceptance: <item>`" in PROMPT
assert "cut the risky capability out of this PR's scope" in PROMPT
print("issue 287 required redesign scope: ok")
