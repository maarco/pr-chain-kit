"""The issue builder's BUILD-FAILED status is outside the PR execution flow."""
import json
import pathlib

flow = json.loads((pathlib.Path(__file__).resolve().parents[1] / "flow.json").read_text())
ends = flow["end_states"]
targets = {target for node in flow["nodes"].values() for target in node.get("next", {}).values()}

assert "BUILD-FAILED" in ends and ends["BUILD-FAILED"].get("retryable") is True
assert "BUILD-FAILED" not in targets, "the PR flow should use STACK-DOWN for UI stack failures"
assert ends["BUILD-FAILED"].get("unused") is True, "the builder-only status is not reachable in the PR flow"
assert "STACK-DOWN" in targets, "the PR flow must route UI stack failures to STACK-DOWN"

print("ok   BUILD-FAILED stays outside the PR flow; UI stack failures use STACK-DOWN")
