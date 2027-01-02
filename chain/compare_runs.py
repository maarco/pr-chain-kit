"""Run one issue brief against named model/effort commands on isolated local branches."""
from __future__ import annotations

import json
import math
import os
import re
import shlex
import subprocess
import time
from pathlib import Path, PureWindowsPath


def _git(repo: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(["git", "-C", str(repo), *args], check=False, text=True, capture_output=True)
    if check and result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip())
    return result.stdout.strip()


def _spend_capped_command(template: str, limit: float) -> list[str]:
    """Add an enforceable budget option to a direct Claude command."""
    template = template.replace("<brief.md>", "{brief}")
    command = shlex.split(template)
    if not command:
        raise ValueError("comparison command cannot be empty")
    if Path(command[0]).name == "codex":
        raise ValueError("Codex comparison commands cannot enforce a per-run spend limit")
    if Path(command[0]).name != "claude":
        raise ValueError("comparison commands must invoke direct Claude; Codex and wrapped commands cannot enforce a spend limit")
    if "{brief}" not in " ".join(command):
        raise ValueError("comparison command must contain <brief.md>")
    capped = [command[0]]
    index = 1
    while index < len(command):
        argument = command[index]
        if argument == "--max-budget-usd":
            index += 2
            continue
        if argument.startswith("--max-budget-usd="):
            index += 1
            continue
        capped.append(argument)
        index += 1
    return [capped[0], "--max-budget-usd", str(limit), *capped[1:]]


def _result(output: str) -> dict:
    for line in reversed(output.splitlines()):
        try:
            record = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(record, dict):
            continue
        if record.get("type") in ("result", "turn.completed"):
            usage = record.get("usage")
            if not isinstance(usage, dict) or not usage:
                usage = record.get("total_token_usage")
            if not isinstance(usage, dict):
                usage = {}
            tokens = record.get("total_tokens")
            if not isinstance(tokens, int) or isinstance(tokens, bool):
                tokens = usage.get("total_tokens")
            if not isinstance(tokens, int) or isinstance(tokens, bool):
                tokens = None
            fields = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
            metric_values = tuple(usage.get(k) for k in fields)
            if (tokens is None and any(value is not None for value in metric_values)
                    and all(value is None or (isinstance(value, int) and not isinstance(value, bool))
                            for value in metric_values)):
                tokens = sum(value or 0 for value in metric_values)
            cost = record.get("total_cost_usd")
            if not isinstance(cost, (int, float)) or isinstance(cost, bool):
                cost = None
            return {"cost": cost, "tokens": tokens}
    return {"cost": None, "tokens": None}


def _table(results: list[dict]) -> str:
    columns = ("Command", "Model", "Effort", "Cost", "Tokens", "Time", "Rounds", "Tests", "Review", "Result")
    rows = [columns]
    for r in results:
        rows.append((r["command"], r["model"], r["effort"],
                     f"${r['cost']:.4f}" if isinstance(r["cost"], (int, float)) else "unknown",
                     str(r["tokens"] if r["tokens"] is not None else "unknown"),
                     f"{r['seconds']}s", "1", "not run", "not run", r["result"]))
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(columns))]
    return "\n".join(" | ".join(str(v).ljust(widths[i]) for i, v in enumerate(row)) for row in rows)


def run(*, repo: Path, worktree_root: Path, work: Path, issue: int, brief: Path,
        commands: list[str], spend_limit: float, command_file: Path | None = None) -> int:
    if len(set(commands)) != len(commands) or len(commands) < 2:
        raise ValueError("provide at least two different --command values")
    if any(isinstance(name, str) and
           ("/" in name or "\\" in name or PureWindowsPath(name).drive) for name in commands):
        raise ValueError("comparison command names cannot contain path separators or drive prefixes")
    if not math.isfinite(spend_limit) or spend_limit <= 0:
        raise ValueError("--spend-limit must be a finite number greater than zero")
    if issue <= 0:
        raise ValueError("issue number must be greater than zero")
    if not brief.is_file():
        raise ValueError(f"issue brief does not exist: {brief}")
    command_file = command_file or Path(os.environ.get("PR_CHAIN_COMMANDS_FILE", Path(__file__).with_name("commands.json")))
    try:
        templates = json.loads(command_file.read_text())
        if not isinstance(templates, dict):
            raise TypeError("comparison command file must contain a JSON object")
        if isinstance(templates.get("commands"), dict) and "role_models" in templates:
            templates = templates["commands"]
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read command definitions: {exc}") from exc
    missing = [name for name in commands if name not in templates]
    if missing:
        raise ValueError("unknown comparison command(s): " + ", ".join(missing))
    prepared = []
    for name in commands:
        if not isinstance(templates[name], str):
            raise TypeError(f"comparison command must be text: {name}")
        model_effort = re.fullmatch(r"(.+)-(low|medium|high|max)", name)
        if not model_effort:
            raise ValueError(f"command name must end with a model effort (-low/-medium/-high/-max): {name}")
        template = templates[name]
        argv = _spend_capped_command(template, spend_limit)
        model, effort = model_effort.groups()
        provider_model = re.search(r"(?:--model|-m)(?:\s+|=)([A-Za-z0-9._:-]+)", template)
        if provider_model:
            model = provider_model.group(1)
        effort_match = re.search(r"(?:--effort\s+|model_reasoning_effort=)(low|medium|high|max)", template)
        if effort_match:
            effort = effort_match.group(1)
        prepared.append((name, model, effort, argv))
    if _git(repo, "status", "--porcelain"):
        raise ValueError("comparison requires a clean source checkout")
    base = _git(repo, "rev-parse", "HEAD")
    run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns()}"
    run_root = work / "comparisons" / f"issue-{issue}-{run_id}"
    run_root.mkdir(parents=True, exist_ok=False)
    worktree_root.mkdir(parents=True, exist_ok=True)
    results = []
    for ordinal, (name, model, effort, argv) in enumerate(prepared, 1):
        branch = f"compare/issue-{issue}-{run_id}-{ordinal}"
        wt = worktree_root / f"compare-issue-{issue}-{run_id}-{ordinal}"
        _git(repo, "worktree", "add", "-b", branch, str(wt), base)
        run_dir = run_root / name
        run_dir.mkdir()
        run_brief = run_dir / "brief.md"
        run_brief.write_text(brief.read_text())
        argv = [part.replace("{brief}", str(run_brief)) for part in argv]
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("GH_", "GITHUB_", "KIT_", "PR_CHAIN_"))}
        start = time.monotonic()
        with (run_dir / "out.jsonl").open("w") as out, (run_dir / "err.txt").open("w") as err:
            try:
                proc = subprocess.run(argv, cwd=wt, env=env, stdin=subprocess.DEVNULL,
                                      stdout=out, stderr=err, check=False)
            except OSError as exc:
                err.write(f"{exc}\n")
                proc = subprocess.CompletedProcess(argv, 127)
        output = (run_dir / "out.jsonl").read_text(errors="replace")
        metrics = _result(output)
        cost = metrics["cost"]
        result = "passed" if proc.returncode == 0 else f"exit {proc.returncode}"
        if isinstance(cost, (int, float)) and cost > spend_limit:
            result = "over limit"
        results.append({"command": name, "model": model, "effort": effort, "spend_limit_usd": spend_limit, "cost": cost,
                        "tokens": metrics["tokens"], "seconds": round(time.monotonic() - start),
                        "branch": branch, "worktree": str(wt), "result": result})
    (run_root / "results.json").write_text(json.dumps({"issue": issue, "base": base, "runs": results}, indent=2) + "\n")
    print(_table(results))
    print("\nLocal branches (not pushed):")
    for result in results:
        print(f"{result['branch']}  {result['worktree']}")
    return 0
