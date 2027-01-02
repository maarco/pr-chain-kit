"""Local comparison runs stay isolated and enforce provider budget options; no model calls are made."""
import json
import contextlib
import io
import os
import pathlib
import shlex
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
assert compare_runs._result('{"type":"result","usage":{"input_tokens":"bad","output_tokens":4}}') == {
    "cost": None, "tokens": None}
for non_object_json in ("[1]", '"result"', "42", "null"):
    assert compare_runs._result(non_object_json) == {"cost": None, "tokens": None}
for output, expected in (
    ('{"type":"result","total_tokens":0,"usage":{"total_tokens":9}}', 0),
    ('{"type":"result","usage":{"total_tokens":0}}', 0),
    ('{"type":"result","usage":{"input_tokens":0,"output_tokens":0}}', 0),
    ('{"type":"result"}', None),
    ('', None),
):
    assert compare_runs._result(output)["tokens"] == expected, (output, expected)
try:
    compare_runs.run(repo=pathlib.Path("."), worktree_root=pathlib.Path("."), work=pathlib.Path("."),
                     issue=74, brief=pathlib.Path("missing"), commands=["one-low", "two-high"], spend_limit=float("nan"))
    raise AssertionError("NaN spend limit accepted")
except ValueError as exc:
    assert "finite" in str(exc)
with tempfile.TemporaryDirectory(prefix="compare-runs-invalid-command-file-") as temp:
    root = pathlib.Path(temp)
    brief = root / "issue.md"
    brief.write_text("Implement the sample issue.\n")
    command_file = root / "commands.json"
    wtroot, work = root / "worktrees", root / "work"
    for invalid_root in ("[]", "null", "42", '"commands"'):
        command_file.write_text(invalid_root)
        try:
            compare_runs.run(repo=pathlib.Path("."), worktree_root=wtroot, work=work, issue=501,
                             brief=brief, commands=["one-low", "two-high"], spend_limit=1.0,
                             command_file=command_file)
            raise AssertionError("non-object command file accepted")
        except TypeError as exc:
            assert "command file must contain a JSON object" in str(exc)
        assert not wtroot.exists()
        assert not work.exists()
kit_root = pathlib.Path(__file__).resolve().parents[2]
for command_file in (kit_root / "chain/commands.json",):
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
    fake_bin = root / "bin with spaces é"
    fake_bin.mkdir()
    fake = fake_bin / "claude"
    fake.write_text("#!/bin/sh\n[ \"$1\" = --max-budget-usd ] && [ \"$2\" = 1.0 ] || exit 1\ncase \"$*\" in\n"
                    "  *'--effort low'*) printf '%s\\n' '{\"type\":\"result\",\"total_tokens\":0}' ;;\n"
                    "  *) printf '%s\\n' '{\"type\":\"result\",\"usage\":\"bad\",\"total_cost_usd\":true}' ;;\nesac\n")
    fake.chmod(0o755)
    brief = root / "issue.md"
    brief.write_text("Implement the sample issue.\n")
    commands = {
        "claude-haiku-low": "claude -p 'Read <brief.md>' --model haiku --effort low",
        "claude-haiku-medium": f"{shlex.quote(str(fake))} --max-budget-usd=9 -p 'Read <brief.md>' --model haiku --effort medium",
    }
    command_file = root / "commands.json"
    command_file.write_text(json.dumps(commands))
    os.environ["PR_CHAIN_COMMANDS_FILE"] = str(command_file)
    os.environ["PATH"] = str(fake_bin) + os.pathsep + os.environ["PATH"]
    output = io.StringIO()
    path_commands = {
        "../../escape-low": commands["claude-haiku-low"],
        "..\\escape-low": commands["claude-haiku-low"],
        "D:escape-low": commands["claude-haiku-low"],
        "safe-low": commands["claude-haiku-low"],
    }
    path_command_file = root / "path-commands.json"
    path_command_file.write_text(json.dumps(path_commands))
    for ordinal, command_name in enumerate(("../../escape-low", "..\\escape-low", "D:escape-low")):
        path_work = root / f"path-work-{ordinal}"
        path_wtroot = root / f"path-worktrees-{ordinal}"
        try:
            compare_runs.run(repo=repo, worktree_root=path_wtroot, work=path_work, issue=74, brief=brief,
                             commands=[command_name, "safe-low"], spend_limit=1.0,
                             command_file=path_command_file)
        except ValueError as exc:
            assert "path" in str(exc)
        else:
            assert not (path_work / "escape-low" / "brief.md").exists(), command_name
            raise AssertionError(f"comparison accepted an unsafe path command name: {command_name}")
        assert not path_work.exists(), path_work
        assert not path_wtroot.exists(), path_wtroot
    with contextlib.redirect_stdout(output):
        assert compare_runs.run(repo=repo, worktree_root=wtroot, work=work, issue=74, brief=brief,
                                commands=list(commands), spend_limit=1.0) == 0
    rows = [line.split("|") for line in output.getvalue().splitlines() if "|" in line]
    assert [row[4].strip() for row in rows[1:]] == ["0", "unknown"]
    assert [row[3].strip() for row in rows[1:]] == ["unknown", "unknown"]
    branches = git(repo, "branch", "--list", "compare/issue-74-*").splitlines()
    assert len(branches) == 2, branches
    worktrees = git(repo, "worktree", "list", "--porcelain")
    assert worktrees.count("worktree ") == 3, worktrees
    comparison_branches = [line for line in worktrees.splitlines()
                           if line.startswith("branch refs/heads/compare/issue-74-")]
    assert len(comparison_branches) == 2, comparison_branches
    reports = list((work / "comparisons").glob("issue-74-*/*/out.jsonl"))
    assert len(reports) == 2
    assert any('"total_tokens":0' in report.read_text() for report in reports)
    result_file = next((work / "comparisons").glob("issue-74-*/results.json"))
    saved = json.loads(result_file.read_text())
    assert [run["tokens"] for run in saved["runs"]] == [0, None]
    assert [run["cost"] for run in saved["runs"]] == [None, None]
    assert [(run["model"], run["effort"], run["spend_limit_usd"]) for run in saved["runs"]] == [
        ("haiku", "low", 1.0), ("haiku", "medium", 1.0)]
print("PASS")
