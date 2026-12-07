"""The redesign brief must preserve the linked issue's required capabilities."""
from pathlib import Path


prompt = (Path(__file__).resolve().parents[1] / "prompts" / "redesign.md").read_text()
prompt = " ".join(prompt.split())

assert "check the linked issue's acceptance list" in prompt, "redesign must check issue acceptance before a cut"
assert "Do not cut a capability required by the linked issue" in prompt
assert "commit nothing" in prompt and "BLOCKED <reason>" in prompt
assert "not required by the linked issue" in prompt and "new-pr-body.md" in prompt
print("redesign acceptance checks passed")
