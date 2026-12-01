"""Local comparison runs stay isolated and enforce provider budget options; no model calls are made."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import compare_runs


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, text=True, capture_output=True).stdout.strip()


assert "--max-budget-usd" in compare_runs._spend_capped_command(
    "claude -p 'Read <brief.md>' --model sonnet --effort low", 0.75)
assert "claude --max-budget-usd 0.75" in " ".join(compare_runs._spend_capped_command(
    "claude --max-budget-usd 9 -p 'Read <brief.md>' --model sonnet --effort low", 0.75))
try:
    compare_runs._spend_capped_command(
        'zsh -lic "claude -p \'Read <brief.md>\' --model sonnet --effort low"', 0.75)
    raise AssertionError("shell-wrapped provider command accepted")
except ValueError as exc:
    assert "direct Claude" in str(exc)
for codex_template in (
    "codex exec -m mock 'Read <brief.md>'",
    'zsh -lic "codex exec -m mock \'Read <brief.md>\' </dev/null"',
):
    try:
        compare_runs._spend_capped_command(codex_template, 0.75)
        raise AssertionError("Codex command accepted without an enforceable per-run spend cap")
    except ValueError as exc:
        assert "Codex" in str(exc) and "spend limit" in str(exc)
assert compare_runs._result('{"type":"turn.completed","usage":{"input_tokens":8,"output_tokens":4}}') == {
    "cost": None, "tokens": 12}
for non_object_json in ("[1]", '"result"', "42", "null"):
    assert compare_runs._result(non_object_json) == {"cost": None, "tokens": None}
try:
    compare_runs.run(repo=pathlib.Path("."), worktree_root=pathlib.Path("."), work=pathlib.Path("."),
                     issue=74, brief=pathlib.Path("missing"), commands=["one-low", "two-high"], spend_limit=float("nan"))
    raise AssertionError("NaN spend limit accepted")
except ValueError as exc:
    assert "finite" in str(exc)
kit_root = pathlib.Path(__file__).resolve().parents[2]
for command_file in (kit_root / "chain/commands.json", kit_root / "examples/kollab/commands.json"):
    definitions = json.loads(command_file.read_text())
    for family in ("claude-haiku", "claude-sonnet", "claude-opus", "codex-luna", "codex-terra", "codex-sol"):
        assert f"{family}-low" in definitions, (command_file, family, "low")
        assert f"{family}-medium" in definitions, (command_file, family, "medium")

with tempfile.TemporaryDirectory(prefix="compare-runs-") as temp:
    root = pathlib.Path(temp)
    repo, wtroot, work = root / "repo", root / "worktrees", root / "work"
    repo.mkdir()
    git_env = {**os.environ, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
               "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, env=git_env)
    (repo / "seed.txt").write_text("same base\n")
    subprocess.run(["git", "-C", str(repo), "add", "seed.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "seed"], check=True, env=git_env)
    fake_bin = root / "bin"
    fake_bin.mkdir()
    fake = fake_bin / "claude"
    fake.write_text("#!/bin/sh\nprintf '%s\\n' '{\"type\":\"result\",\"total_cost_usd\":0.25,\"usage\":{\"total_tokens\":12}}'\n")
    fake.chmod(0o755)
    brief = root / "issue.md"
    brief.write_text("Implement the sample issue.\n")
    commands = {
        "claude-haiku-low": "claude -p 'Read <brief.md>' --model haiku --effort low",
        "claude-haiku-medium": "claude -p 'Read <brief.md>' --model haiku --effort medium",
    }
    command_file = root / "commands.json"
    command_file.write_text(json.dumps(commands))
    os.environ["PR_CHAIN_COMMANDS_FILE"] = str(command_file)
    os.environ["PATH"] = str(fake_bin) + os.pathsep + os.environ["PATH"]
    assert compare_runs.run(repo=repo, worktree_root=wtroot, work=work, issue=74, brief=brief,
                            commands=list(commands), spend_limit=1.0) == 0
    branches = git(repo, "branch", "--list", "compare/issue-74-*").splitlines()
    assert len(branches) == 2, branches
    worktrees = git(repo, "worktree", "list", "--porcelain")
    assert worktrees.count("worktree ") == 3, worktrees
    comparison_branches = [line for line in worktrees.splitlines()
                           if line.startswith("branch refs/heads/compare/issue-74-")]
    assert len(comparison_branches) == 2, comparison_branches
    reports = list((work / "comparisons").glob("issue-74-*/*/out.jsonl"))
    assert len(reports) == 2
    assert all('"total_cost_usd":0.25' in report.read_text() for report in reports)
    result_file = next((work / "comparisons").glob("issue-74-*/results.json"))
    saved = json.loads(result_file.read_text())
    assert [(run["model"], run["effort"], run["spend_limit_usd"]) for run in saved["runs"]] == [
        ("haiku", "low", 1.0), ("haiku", "medium", 1.0)]
print("PASS")
