"""The UI proof instructions keep frontend and proof paths together as shell arguments."""
import shlex
from pathlib import Path

root = Path(__file__).resolve().parents[2]
prompt = (root / "chain/prompts/ui-review.md").read_text(encoding="utf-8")
git_line = next(line for line in prompt.splitlines() if "--relative --name-only" in line)
git_command = git_line.split("`", 2)[1].replace("{{WT}}", "/tmp/worktree").replace("{{FE}}", "frontend folder")
git_args = shlex.split(git_command)
proof_line = next(line for line in prompt.splitlines() if "<proof path printed by the git diff above>" in line)
proof_command = proof_line.split("`", 2)[1].replace(
    "<proof path printed by the git diff above>", "tests/acceptance group/proof.browser.mjs")
proof_args = shlex.split(proof_command)
failures = []
if git_args[:3] != ["git", "-C", "/tmp/worktree/frontend folder"]:
    failures.append(("git frontend path", git_args[:5]))
node_path = proof_args[proof_args.index("node") + 1]
if node_path != "tests/acceptance group/proof.browser.mjs":
    failures.append(("node proof path", node_path))
assert not failures, failures

print("issue 939 UI prompt paths: PASS")
