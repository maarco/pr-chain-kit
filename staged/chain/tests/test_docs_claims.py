"""README claims must match the code (#573).

test_docs_coverage.py checks that commands, config sections and config keys are *named* in the docs. This file checks
that what README.md says about them is still true:

1. Every path in the README Layout block exists, and every top-level tracked directory is listed.
2. Every role in chain/models.json is documented, every command it names exists in chain/commands.json, and a
   non-Claude model role is named in README.md.
3. Every reviewer sandbox backend in bin/pr-chain's READ_ONLY_POLICY is named in README.md.
4. The README [land] defaults match chain/config.py.
5. README test instructions name the pytest-only discovery script and starter-pack tests.
"""
import ast
import json
import pathlib
import re
import subprocess
import sys

root = pathlib.Path(__file__).resolve().parents[2]
readme = (root / "README.md").read_text()
docs = readme + (root / "docs/OPERATOR.md").read_text()
fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


def workflow_run_script(workflow, name):
    job = re.search(r"(?ms)^  tests:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", workflow)
    if job is None:
        return None
    job_text = job.group(1)
    marker = f"      - name: {name}\n"
    step_start = job_text.find(marker)
    if step_start < 0:
        return None
    step_end = job_text.find("\n      - name: ", step_start + len(marker))
    step = job_text[step_start:step_end if step_end >= 0 else len(job_text)]
    run = re.search(r"(?m)^        run: \|\n", step)
    if run is None:
        return None
    lines = []
    for line in step[run.end():].splitlines():
        if line.startswith("          "):
            lines.append(line[10:])
        elif not line.strip():
            lines.append("")
        else:
            break
    return "\n".join(lines).strip()


def workflow_test_steps_are_enforced(workflow):
    job = re.search(r"(?ms)^  tests:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", workflow)
    if job is None or re.search(r"(?m)^    (?:if|continue-on-error):", job.group(1)):
        return False
    for name in ("Tests", "Pytest tests"):
        marker = f"      - name: {name}\n"
        step_start = job.group(1).find(marker)
        if step_start < 0:
            return False
        step_end = job.group(1).find("\n      - ", step_start + len(marker))
        step = job.group(1)[step_start:step_end if step_end >= 0 else len(job.group(1))]
        if re.search(r"(?m)^        (?:if|continue-on-error):", step):
            return False
    return True


# ---- rule 1: the README Layout block lists real paths and every top-level directory
layout = re.search(r"^## Layout\n\n```\n(.*?)\n```", readme, re.DOTALL | re.MULTILINE)
check("found the README Layout block", layout is not None, True)
if layout:
    layout_paths = []
    layout_base = pathlib.PurePosixPath(".")
    for line in layout.group(1).splitlines():
        row = re.match(r"^(\S+)\s{2,}(.*)$", line)
        if row:
            path = row.group(1)
            layout_paths.append(path)
            entry = pathlib.PurePosixPath(path)
            layout_base = entry if path.endswith("/") else entry.parent
            description = row.group(2)
        else:
            description = line
        for token in re.findall(r"[^\s,;()]+", description):
            token = token.strip("`[]{}\"'")
            if not token or token.startswith(("*", ".")):
                continue
            if token.endswith("/") and token.count("/") == 1:
                layout_paths.append(str(layout_base / token))
            elif "/" in token:
                layout_paths.append(token)
            elif token.endswith((".toml", ".json", ".py", ".md", ".yml", ".yaml")):
                layout_paths.append(str(layout_base / token))
    check("found the README Layout paths", len(layout_paths) >= 8, True)
    check("every README Layout path exists", sorted(p for p in layout_paths if not (root / p).exists()), [])
    tracked = subprocess.run(["git", "-C", str(root), "ls-files"], check=False, capture_output=True, text=True)
    check("git ls-files works", tracked.returncode, 0)
    top_dirs = sorted({p.split("/")[0] for p in tracked.stdout.split() if "/" in p})
    listed = {p.split("/")[0] for p in layout_paths}
    check("every top-level tracked directory is in the README Layout",
          sorted(d for d in top_dirs if d not in listed), [])
    required_nested = {"bin/pr-chain-check-config", "docs/RUNNERS.md", "docs/specs", "chain/ENGINE.md"}
    check("required nested README Layout paths are listed",
          sorted(required_nested - set(layout_paths)), [])

kit_cli = (root / "pr_chain_kit/cli.py").read_text()
kit_dispatch = re.search(r"^SCRIPTS = \{([^}]*)\}", kit_cli, re.MULTILINE)
check("found the kit command dispatch table", kit_dispatch is not None, True)
if layout and kit_dispatch:
    kit_commands = set(re.findall(r'"([^"]+)"\s*:', kit_dispatch.group(1)))
    kit_commands.update(re.findall(r'^\s+if cmd == "([^"]+)":', kit_cli, re.MULTILINE))
    kit_listing = re.search(r"^pr_chain_kit/\s+the `pr-chain` command \(([^;]*);",
                            layout.group(1), re.MULTILINE)
    check("found README kit command list", kit_listing is not None, True)
    if kit_listing:
        documented_commands = {command.strip() for command in kit_listing.group(1).split(",")}
        check("README kit command list matches pr_chain_kit.cli",
              sorted(kit_commands ^ documented_commands), [])

# ---- rule 2: models.json roles and commands match the docs
models = json.loads((root / "chain/models.json").read_text())
commands = json.loads((root / "chain/commands.json").read_text())
check("found the shipped models", len(models) >= 5, True)
check("every model role is documented", sorted(r for r in models if not re.search(rf"\b{re.escape(r)}\b", docs)), [])
check("every model command exists in commands.json",
      sorted(c for c in models.values() if c.removeprefix("cmd:") not in commands), [])
stage_roles = re.search(r"`models\.json` runs every stage \(([^)]*)\)", readme)
check("found the README model-role list", stage_roles is not None, True)
documented_roles = {role.strip() for role in stage_roles.group(1).split(",")} if stage_roles else set()
check("README model roles match models.json", sorted(set(models) ^ documented_roles), [])
configured_commands = {c.removeprefix("cmd:") for c in models.values()}
model_claim = re.search(r"`models\.json` runs every stage.*?(?= To use)", readme, re.DOTALL)
check("found the README model command claim", model_claim is not None, True)
if model_claim:
    claimed_commands = set(re.findall(r"`([^`]+)`", model_claim.group())) - {"models.json"}
    check("README model commands match models.json", sorted(configured_commands ^ claimed_commands), [])
non_claude = sorted(r for r, c in models.items()
                    if not commands.get(c.removeprefix("cmd:"), "").lstrip().startswith("claude "))
if non_claude:
    check("README names the non-Claude model roles",
          sorted(r for r in non_claude if r not in documented_roles), [])
    check("README does not claim every stage is Claude", "Claude commands for every stage" in readme, False)

# ---- rule 3: every reviewer sandbox backend the chain can use is named in README.md
cli = (root / "bin/pr-chain").read_text()
policy = re.search(r"READ_ONLY_POLICY\s*=\s*\((.*?)\)\n", cli, re.DOTALL)
check("found READ_ONLY_POLICY in bin/pr-chain", policy is not None, True)
if policy:
    backends = re.findall(r'shutil\.which\("([^"]+)"\)', policy.group(1))
    if "post-run-clean-check" in policy.group(1):
        backends.append("post-run clean-worktree check")
    check("found the reviewer sandbox backends", bool(backends), True)
    flat_readme = " ".join(readme.split())
    reviewer_claim = re.search(r"^.*Reviewers run under.*$", readme, re.MULTILINE)
    check("found the README reviewer sandbox claim", reviewer_claim is not None, True)
    if reviewer_claim:
        documented_backends = set(re.findall(r"`([^`]+)`", reviewer_claim.group()))
        if "post-run clean-worktree check" in flat_readme:
            documented_backends.add("post-run clean-worktree check")
        check("README sandbox backends match READ_ONLY_POLICY",
              sorted(set(backends) ^ documented_backends), [])
    config_source = (root / "chain/config.py").read_text()
    sandbox_default = re.search(r'self\.require_sandbox = bool\(agent\.get\("require_sandbox", (True|False)\)\)',
                                config_source)
    fallback = re.search(r"if not sandbox and not bwrap:\s+if not CFG\.require_sandbox:\s+return cmd\b.*?"
                         r"\s+raise RuntimeError\(", cli, re.DOTALL)
    requires_sandbox_without_backend = (fallback is not None and sandbox_default is not None
                                        and sandbox_default.group(1) == "True")
    check("found source require_sandbox fallback behavior", requires_sandbox_without_backend, True)
    table_claim = "Set this to `false` only when neither is installed" in flat_readme
    paragraph_claim = "When neither is installed they refuse to start unless `[agent] require_sandbox = false`" \
        in flat_readme
    check("README sandbox fallback claim matches source",
          requires_sandbox_without_backend and table_claim and paragraph_claim, True)
    template = " ".join((root / "pr-chain.toml").read_text().split())
    template_claim = "Without either they refuse to start unless this is false; then only the post-run clean-worktree" \
        in template
    check("config template sandbox fallback claim matches source",
          requires_sandbox_without_backend and template_claim, True)
    sandbox_tools = {backend for backend in backends if backend != "post-run clean-worktree check"}
    config_comment = re.search(r"self\.require_sandbox = .*?# (.*)", config_source)
    check("found the config require_sandbox comment", config_comment is not None, True)
    template_comment = " ".join((root / "pr-chain.toml").read_text().split())
    if config_comment:
        check("chain/config.py comment names each reviewer sandbox backend",
              sorted(backend for backend in sandbox_tools if backend not in config_comment.group(1)), [])
    check("config template names each reviewer sandbox backend",
          sorted(backend for backend in sandbox_tools if backend not in template_comment), [])

# ---- rule 4: the README [land] defaults match chain/config.py
cfg = (root / "chain/config.py").read_text()
defaults = {
    "mode": re.search(r'land\.get\("mode", "([^"]+)"\)', cfg),
    "max_base_age_hours": re.search(r'land\.get\("max_base_age_hours", (\d+)\)', cfg),
    "batch_branch_prefix": re.search(r'land\.get\("batch_branch_prefix"\) or "([^"]+)"', cfg),
}
check("found the [land] defaults in chain/config.py", sorted(k for k, m in defaults.items() if m is None), [])
land_table = re.search(r"^\| `\[land\]` key \| Default \| Meaning \|\n\| --- \| --- \| --- \|\n((?:\|.*\n)+)",
                       readme, re.MULTILINE)
check("found the README [land] defaults table", land_table is not None, True)
if land_table and all(defaults.values()):
    rows = dict(re.findall(r"^\| `([a-z_]+)` \| `([^`]+)` \|", land_table.group(1), re.MULTILINE))
    expected = {k: (m.group(1) if k == "max_base_age_hours" else f'"{m.group(1)}"') for k, m in defaults.items()}
    check("README [land] defaults match chain/config.py",
          sorted(k for k in expected if rows.get(k) != expected[k]), [])

# ---- rule 5: README test instructions match the CI test targets
tests = re.search(r"^## Tests\n(.*?)(?=^## |\Z)", readme, re.DOTALL | re.MULTILINE)
check("found the README Tests section", tests is not None, True)
if tests:
    test_section = tests.group(1)
    ci = (root / ".github/workflows/ci.yml").read_text()
    tests_script = workflow_run_script(ci, "Tests")
    pytest_script = workflow_run_script(ci, "Pytest tests")
    check("found CI test scripts", tests_script is not None and pytest_script is not None, True)
    test_steps_enforced = workflow_test_steps_are_enforced(ci)
    check("CI test steps are unconditionally enforced", test_steps_enforced, True)
    expected_tests_script = (
        'run_dir="$(mktemp -d "$RUNNER_TEMP/pr-chain-tests.XXXXXX")"\n'
        'mkdir -p "$run_dir/chain/tests"\n'
        'jobs="$(getconf _NPROCESSORS_ONLN)"\n'
        'if [ "$SELF_HOSTED" = true ]; then jobs=$(( (jobs + 1) / 2 )); fi\n'
        "printf '%s\\n' chain/tests/test_*.py |\n"
        '  xargs -P "$jobs" -I{} sh -c \'python -B "$1" > "$2/$1.log" 2>&1 || touch "$2/$1.failed"\' _ {} "$run_dir"\n'
        'fail=0\n'
        'for t in chain/tests/test_*.py; do\n'
        '  if [ -e "$run_dir/$t.failed" ]; then echo "FAIL $t"; tail -40 "$run_dir/$t.log"; fail=1; else echo "ok   $t"; fi\n'
        'done\n'
        'exit $fail'
    )
    expected_pytest_script = (
        "targets_text=$(python -B chain/check_test_discovery.py)\n"
        "targets=($targets_text)\n"
        "if [ -d starter-pack/tests ]; then targets+=(starter-pack/tests); fi\n"
        'python -m pytest -q "${targets[@]}"'
    )
    configured_targets = {
        "chain/tests/test_*.py": test_steps_enforced and tests_script == expected_tests_script,
        "chain/check_test_discovery.py": test_steps_enforced and pytest_script == expected_pytest_script,
        "starter-pack/tests": test_steps_enforced and pytest_script == expected_pytest_script
        and (root / "starter-pack/tests").is_dir(),
    }
    documented_targets = {target for target in configured_targets if target in test_section}
    ci_targets = {target for target, configured in configured_targets.items() if configured}
    check("README test targets match CI workflow", sorted(ci_targets ^ documented_targets), [])

# ---- rule 6: README issue-path command claims match the CLI
issues = re.search(r"^## Issues\n(.*?)(?=^## |\Z)", readme, re.DOTALL | re.MULTILINE)
check("found the README Issues section", issues is not None, True)
if issues:
    cli_tree = ast.parse(cli)
    supported_commands = set()
    for node in ast.walk(cli_tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_parser" and node.args and isinstance(node.args[0], ast.Constant)):
            if isinstance(node.args[0].value, str):
                supported_commands.add(node.args[0].value)
        if not isinstance(node, ast.For) or not isinstance(node.target, ast.Name):
            continue
        parser_uses_loop_name = any(
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr == "add_parser"
            and call.args
            and isinstance(call.args[0], ast.Name)
            and call.args[0].id == node.target.id
            for call in ast.walk(node)
        )
        if parser_uses_loop_name and isinstance(node.iter, (ast.Tuple, ast.List)):
            supported_commands.update(
                item.value for item in node.iter.elts
                if isinstance(item, ast.Constant) and isinstance(item.value, str)
            )
    issue_commands = {
        command for command in ("auto", "issue", "scout")
        if re.search(rf"`pr-chain {command}\b", issues.group(1))
    }
    check("README issue commands match CLI", sorted(issue_commands - supported_commands), [])

print("\nFAILED: " + ", ".join(fails) if fails else "\nall docs claims checks passed")
sys.exit(1 if fails else 0)
