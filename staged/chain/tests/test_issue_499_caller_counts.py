"""#499: the guard counts each account's GitHub calls per caller, so the busiest caller can be named from the host."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
os.environ["PR_CHAIN_STATE_DIR"] = STATE = tempfile.mkdtemp(prefix="gh499-state-")
os.environ["GH_TOKEN"] = "ghp_" + "C" * 36
import github


def spawn(argv, env=None, cwd=None, timeout=300, input=None):
    args = [str(a) for a in argv[1:]]
    if args[:2] == ["api", "user"]:
        return subprocess.CompletedProcess(argv, 0, "chainbot\n", "")
    return subprocess.CompletedProcess(argv, 0, "{}", "")


github.set_spawn(spawn)
sys.argv[0] = "/opt/kit/bin/pr-chain"
for _ in range(3):
    github.run(["pr", "view", "7", "-R", "o/r", "--json", "state"])
github.run(["issue", "list", "-R", "o/r", "--json", "number"])
github.run(["api", "graphql", "-f", "query=x"])
github.run(["api", "repos/o/r/pulls"])

state = json.loads((pathlib.Path(STATE) / "gh-limit" / "chainbot.graphql.json").read_text())
assert state.get("callers") == {"pr-chain pr view": 3, "pr-chain issue list": 1, "pr-chain api graphql": 1}, state
core = json.loads((pathlib.Path(STATE) / "gh-limit" / "chainbot.core.json").read_text())
assert core.get("callers") == {"pr-chain api": 1}, core

# A new hour keeps the last hour's callers under prev and starts the count again.
real = time.time
time.time = lambda: real() + 3600
try:
    github.run(["pr", "view", "7", "-R", "o/r", "--json", "state"])
finally:
    time.time = real
state = json.loads((pathlib.Path(STATE) / "gh-limit" / "chainbot.graphql.json").read_text())
assert state["callers"] == {"pr-chain pr view": 1}, state
assert state["prev"]["callers"]["pr-chain pr view"] == 3, state

print("test_issue_499_caller_counts: ok")
