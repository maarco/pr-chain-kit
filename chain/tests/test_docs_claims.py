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
readme = re.sub(r"<!--.*?-->", "", (root / "README.md").read_text(), flags=re.DOTALL)
operator = re.sub(r"<!--.*?-->", "", (root / "docs/OPERATOR.md").read_text(), flags=re.DOTALL)
docs = readme + operator
fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))
    if not ok:
        fails.append(name)


def assigned_value(function, name):
    for statement in function.body:
        if not isinstance(statement, ast.Assign):
            continue
        if any((isinstance(target, ast.Name) and target.id == name)
               or (isinstance(target, ast.Attribute) and target.attr == name)
               for target in statement.targets):
            return statement.value
    return None


def land_default(expression, key):
    if expression is None:
        return None
    call = next((node for node in ast.walk(expression)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                 and node.func.attr == "get" and isinstance(node.func.value, ast.Name)
                 and node.func.value.id == "land" and node.args
                 and isinstance(node.args[0], ast.Constant) and node.args[0].value == key), None)
    if call is None:
        return None
    if len(call.args) > 1:
        try:
            return ast.literal_eval(call.args[1])
        except (ValueError, TypeError):
            return None
    if key == "batch_branch_prefix":
        fallback = next((node.values[-1] for node in ast.walk(expression)
                         if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and node.values), None)
        try:
            return ast.literal_eval(fallback) if fallback is not None else None
        except (ValueError, TypeError):
            return None
    return None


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
    events = re.search(r"(?ms)^on:\n(.*?)(?=^[A-Za-z0-9_-]+:|\Z)", workflow)
    if (events is None
            or " ".join(events.group(1).split()) != "pull_request: push: branches: [main] workflow_call:"):
        return False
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
kit_tree = ast.parse(kit_cli)
kit_dispatch = next((node.value for node in kit_tree.body if isinstance(node, ast.Assign)
                     and any(isinstance(target, ast.Name) and target.id == "SCRIPTS" for target in node.targets)), None)
check("found the kit command dispatch table", kit_dispatch is not None, True)
if layout and kit_dispatch is not None:
    try:
        dispatch_map = ast.literal_eval(kit_dispatch)
    except (ValueError, TypeError):
        dispatch_map = None
    check("kit command dispatch table is a literal map", isinstance(dispatch_map, dict), True)
    kit_commands = set(dispatch_map) if isinstance(dispatch_map, dict) else set()
    kit_main = next((node for node in kit_tree.body
                     if isinstance(node, ast.FunctionDef) and node.name == "main"), None)
    check("found the kit CLI main function", kit_main is not None, True)
    if kit_main:
        for statement in kit_main.body:
            if (isinstance(statement, ast.If) and isinstance(statement.test, ast.Compare)
                    and isinstance(statement.test.left, ast.Name) and statement.test.left.id == "cmd"
                    and len(statement.test.ops) == 1 and isinstance(statement.test.ops[0], ast.Eq)
                    and len(statement.test.comparators) == 1 and isinstance(statement.test.comparators[0], ast.Constant)
                    and isinstance(statement.test.comparators[0].value, str)):
                kit_commands.add(statement.test.comparators[0].value)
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
stage_roles = re.search(r"(?m)^- The shipped `models\.json` runs every stage \(([^)]*)\) on", readme)
check("found the README model-role list", stage_roles is not None, True)
documented_roles = {role.strip() for role in stage_roles.group(1).split(",")} if stage_roles else set()
check("README model roles match models.json", sorted(set(models) ^ documented_roles), [])
configured_commands = {c.removeprefix("cmd:") for c in models.values()}
model_claim = re.search(r"(?ms)^- The shipped `models\.json` runs every stage.*?(?= To use)", readme)
model_paragraph_match = re.search(r"(?ms)^- The shipped `models\.json`.*?(?=^\s*-\s|\n\n|\Z)", readme)
model_paragraph = " ".join(model_paragraph_match.group().split()) if model_paragraph_match else ""
expected_model_paragraph = (
    "- The shipped `models.json` runs every stage (build, scout, review, fix, gate, addendum, ui, escalate, redesign) "
    "on Codex (`codex-luna-max`). To use Claude or another model, edit the stage entries in the copied `models.json` "
    "to `cmd:` names from the adjacent `commands.json`, or use the board. Check the command, model, shell and CLI login "
    "work in your environment. See [model settings](docs/OPERATOR.md#commands)."
)
check("found the README model command claim", model_claim is not None, True)
if model_claim:
    claimed_commands = set(re.findall(r"`([^`]+)`", model_claim.group())) - {"models.json"}
    check("README model commands match models.json",
          sorted(configured_commands ^ claimed_commands) == [] and model_paragraph == expected_model_paragraph, True)
non_claude = sorted(r for r, c in models.items()
                    if not commands.get(c.removeprefix("cmd:"), "").lstrip().startswith("claude "))
if non_claude:
    check("README names the non-Claude model roles",
          sorted(r for r in non_claude if r not in documented_roles), [])
    check("README does not claim every stage is Claude", "Claude commands for every stage" in readme, False)

# ---- rule 3: every reviewer sandbox backend the chain can use is named in README.md
cli = (root / "bin/pr-chain").read_text()
cli_tree = ast.parse(cli)
config_source = (root / "chain/config.py").read_text()
config_tree = ast.parse(config_source)
cfg_class = next((node for node in config_tree.body
                  if isinstance(node, ast.ClassDef) and node.name == "Cfg"), None)
cfg_load = next((node for node in cfg_class.body
                 if isinstance(node, ast.FunctionDef) and node.name == "load"), None) if cfg_class else None
policy_assignment = next((node for node in cli_tree.body if isinstance(node, ast.Assign)
                          and any(isinstance(target, ast.Name) and target.id == "READ_ONLY_POLICY"
                                  for target in node.targets)), None)
policy = policy_assignment.value if policy_assignment else None
check("found READ_ONLY_POLICY in bin/pr-chain", policy is not None, True)
if policy is not None:
    backends = []
    for node in ast.walk(policy):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "which"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "shutil"
                and node.args and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            backends.append(node.args[0].value)
        if isinstance(node, ast.Constant) and node.value == "post-run-clean-check-v1":
            backends.append("post-run clean-worktree check")
    check("found the reviewer sandbox backends", bool(backends), True)
    reviewer_claim = re.search(r"(?m)^- Reviewers run under.*$", readme)
    reviewer_paragraph_match = re.search(r"(?ms)^- Reviewers run under.*?(?=^\s*-\s|\n\n|\Z)", readme)
    reviewer_paragraph = " ".join(reviewer_paragraph_match.group().split()) if reviewer_paragraph_match else ""
    expected_reviewer_paragraph = (
        "- Reviewers run under macOS `sandbox-exec` or Linux bubblewrap (`bwrap`) with writes to the checkout denied. "
        "When neither is installed they refuse to start unless `[agent] require_sandbox = false`; then only the "
        "post-run clean-worktree check guards, and a reviewer that changed the worktree has its verdict thrown out. "
        "Optional named sandbox profiles are described in the config template."
    )
    check("found the README reviewer sandbox claim", reviewer_claim is not None, True)
    if reviewer_claim:
        documented_backends = set(re.findall(r"`([^`]+)`", reviewer_claim.group()))
        reviewer_sentence = reviewer_paragraph.split(".", 1)[0].removeprefix("- ")
        expected_reviewer_sentence = (
            "Reviewers run under macOS `sandbox-exec` or Linux bubblewrap (`bwrap`) "
            "with writes to the checkout denied"
        )
        if "post-run clean-worktree check" in reviewer_paragraph:
            documented_backends.add("post-run clean-worktree check")
        check("README sandbox backends match READ_ONLY_POLICY",
              sorted(set(backends) ^ documented_backends) == [] and reviewer_sentence == expected_reviewer_sentence
              and reviewer_paragraph == expected_reviewer_paragraph, True)
    sandbox_assignment = next((statement.value for statement in cfg_load.body if isinstance(statement, ast.Assign)
                               and any(isinstance(target, ast.Attribute) and target.attr == "require_sandbox"
                                       for target in statement.targets)), None) if cfg_load else None
    sandbox_default = None
    sandbox_get = next((node for node in ast.walk(cfg_load) if isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
                        and len(node.args) > 1 and isinstance(node.args[0], ast.Constant)
                        and node.args[0].value == "require_sandbox"), None) if cfg_load else None
    if sandbox_get is not None:
        try:
            sandbox_default = ast.literal_eval(sandbox_get.args[1])
        except (ValueError, TypeError):
            pass
    readonly_function = next((node for node in cli_tree.body
                              if isinstance(node, ast.FunctionDef) and node.name == "readonly_agent_command"), None)
    outer_fallback = next((statement for statement in readonly_function.body
                           if isinstance(statement, ast.If) and isinstance(statement.test, ast.BoolOp)
                           and isinstance(statement.test.op, ast.And) and len(statement.test.values) == 2
                           and all(isinstance(value, ast.UnaryOp) and isinstance(value.op, ast.Not)
                                   and isinstance(value.operand, ast.Name)
                                   for value in statement.test.values)
                           and [value.operand.id for value in statement.test.values] == ["sandbox", "bwrap"]),
                          None) if readonly_function else None
    inner_fallback = next((statement for statement in outer_fallback.body
                           if isinstance(statement, ast.If) and isinstance(statement.test, ast.UnaryOp)
                           and isinstance(statement.test.op, ast.Not)
                           and isinstance(statement.test.operand, ast.Attribute)
                           and statement.test.operand.attr == "require_sandbox"
                           and isinstance(statement.test.operand.value, ast.Name)
                           and statement.test.operand.value.id == "CFG"), None) if outer_fallback else None
    guarded_return = (
        inner_fallback is not None
        and len(inner_fallback.body) == 1
        and isinstance(inner_fallback.body[0], ast.Return)
        and isinstance(inner_fallback.body[0].value, ast.Name)
        and inner_fallback.body[0].value.id == "cmd"
        and not inner_fallback.orelse
    )
    raises_runtime_error = (
        outer_fallback is not None
        and len(outer_fallback.body) == 2
        and outer_fallback.body[0] is inner_fallback
        and not outer_fallback.orelse
        and isinstance(outer_fallback.body[1], ast.Raise)
        and isinstance(outer_fallback.body[1].exc, ast.Call)
        and isinstance(outer_fallback.body[1].exc.func, ast.Name)
        and outer_fallback.body[1].exc.func.id == "RuntimeError"
    )
    requires_sandbox_without_backend = guarded_return and raises_runtime_error and sandbox_default is True
    check("found source require_sandbox fallback behavior", requires_sandbox_without_backend, True)
    sandbox_table = re.search(r"(?m)^\| `\[agent\] require_sandbox` \| (.*?) \|$", readme)
    table_sentences = [sentence.strip() for sentence in sandbox_table.group(1).split(".") if sentence.strip()] \
        if sandbox_table else []
    expected_table_sentences = [
        "Reviewers run under macOS `sandbox-exec` or Linux `bwrap` with writes to the checkout denied",
        "Set this to `false` only when neither is installed: then a reviewer that changed the worktree has its verdict thrown out",
    ]
    reviewer_sentences = [sentence.strip().removeprefix("- ") for sentence in reviewer_paragraph.split(".")
                          if sentence.strip()]
    expected_reviewer_sentences = [
        "Reviewers run under macOS `sandbox-exec` or Linux bubblewrap (`bwrap`) with writes to the checkout denied",
        ("When neither is installed they refuse to start unless `[agent] require_sandbox = false`; then only the "
         "post-run clean-worktree check guards, and a reviewer that changed the worktree has its verdict thrown out"),
        "Optional named sandbox profiles are described in the config template",
    ]
    table_claim = table_sentences == expected_table_sentences
    paragraph_claim = reviewer_sentences == expected_reviewer_sentences
    check("README sandbox fallback claim matches source",
          requires_sandbox_without_backend and table_claim and paragraph_claim, True)
    template_source = (root / "pr-chain.toml").read_text()
    agent_section = re.search(r"(?ms)^\[agent\]\s*\n(.*?)(?=^\[|\Z)", template_source)
    check("found the agent config template section", agent_section is not None, True)
    agent_lines = agent_section.group(1).splitlines() if agent_section else []
    sandbox_setting_line = next((index for index, line in enumerate(agent_lines)
                                 if re.match(r"^require_sandbox\s*=", line)), None)
    check("found the require_sandbox template setting", sandbox_setting_line is not None, True)
    template_comment = (" ".join(agent_lines[max(0, sandbox_setting_line - 3):sandbox_setting_line])
                        if sandbox_setting_line is not None else "")
    template_text = " ".join(line.partition("#")[2].strip() for line in agent_lines[
        max(0, sandbox_setting_line - 3):sandbox_setting_line] if "#" in line) if sandbox_setting_line is not None else ""
    template_sentences = [sentence.strip() for sentence in template_text.split(".") if sentence.strip()]
    expected_template_sentences = [
        "Reviewers (review, gate, addendum, ui) run under macOS sandbox-exec or Linux bubblewrap (bwrap) with writes to the checkout denied",
        "Without either they refuse to start unless this is false; then only the post-run clean-worktree check guards",
    ]
    template_claim = template_sentences == expected_template_sentences
    check("config template sandbox fallback claim matches source",
          requires_sandbox_without_backend and template_claim, True)
    sandbox_tools = {backend for backend in backends if backend != "post-run clean-worktree check"}
    config_comment = (config_source.splitlines()[sandbox_assignment.lineno - 1].partition("#")[2]
                      if sandbox_assignment is not None and "#" in
                      config_source.splitlines()[sandbox_assignment.lineno - 1] else "")
    check("found the config require_sandbox comment", bool(config_comment), True)
    if config_comment:
        check("chain/config.py comment names each reviewer sandbox backend",
              config_comment.strip() == "reviewers refuse to start without sandbox-exec or bwrap"
              and sorted(backend for backend in sandbox_tools if backend not in config_comment) == [], True)
    check("config template names each reviewer sandbox backend",
          sorted(backend for backend in sandbox_tools if backend not in template_comment), [])

# ---- rule 4: the README [land] defaults match chain/config.py
land_mode = land_default(assigned_value(cfg_load, "land_mode") if cfg_load else None, "mode")
max_base_age = land_default(assigned_value(cfg_load, "age") if cfg_load else None, "max_base_age_hours")
batch_prefix = land_default(assigned_value(cfg_load, "batch_branch_prefix") if cfg_load else None,
                            "batch_branch_prefix")
defaults = {
    "mode": land_mode,
    "max_base_age_hours": max_base_age,
    "batch_branch_prefix": batch_prefix,
}
check("found the [land] defaults in chain/config.py", sorted(k for k, value in defaults.items() if value is None), [])
land_table = re.search(r"^\| `\[land\]` key \| Default \| Meaning \|\n\| --- \| --- \| --- \|\n((?:\|.*\n)+)",
                       readme, re.MULTILINE)
check("found the README [land] defaults table", land_table is not None, True)
if land_table and all(value is not None for value in defaults.values()):
    row_matches = re.findall(r"^\| `([a-z_]+)` \| `([^`]+)` \|", land_table.group(1), re.MULTILINE)
    rows = dict(row_matches)
    expected = {key: str(value) if key == "max_base_age_hours" else f'"{value}"'
                for key, value in defaults.items()}
    check("README [land] defaults match chain/config.py",
          len(row_matches) == len(rows) and sorted(k for k in expected if rows.get(k) != expected[k]) == [], True)

# ---- rule 5: README test instructions match the CI test targets
tests = re.search(r"^## Tests\n(.*?)(?=^## |\Z)", readme, re.DOTALL | re.MULTILINE)
check("found the README Tests section", tests is not None, True)
if tests:
    test_section = tests.group(1)
    readme_test_block = re.search(r"(?ms)^```bash\n(.*?)\n```", test_section)
    expected_readme_test_commands = [
        'for t in chain/tests/test_*.py; do python3 -B "$t"; done',
        "python3 -m pytest -q $(python3 -B chain/check_test_discovery.py)   # the modules that only run under pytest",
    ]
    readme_test_commands = readme_test_block.group(1).splitlines() if readme_test_block else []
    readme_ci_claim = (
        "CI runs the same files in parallel, then the pytest-only modules "
        "(`python -B chain/check_test_discovery.py` lists them) and `starter-pack/tests`."
    )
    expected_test_prose = (
        readme_ci_claim + " The suite uses scratch repositories; tests may run real tools, downloads and a browser, "
        "but never need a GitHub login."
    )
    test_prose = re.sub(r"(?ms)^```.*?^```\s*", "", test_section)
    test_prose = " ".join(test_prose.split())
    ci = (root / ".github/workflows/ci.yml").read_text()
    tests_script = workflow_run_script(ci, "Tests")
    pytest_script = workflow_run_script(ci, "Pytest tests")
    check("found CI test scripts", tests_script is not None and pytest_script is not None, True)
    check("README test command block matches the supported test commands",
          readme_test_commands == expected_readme_test_commands, True)
    ci_claim_is_affirmative = test_prose == expected_test_prose
    check("README CI test target statement is affirmative", ci_claim_is_affirmative, True)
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
    documented_targets = set()
    if readme_test_commands == expected_readme_test_commands:
        documented_targets.update({"chain/tests/test_*.py", "chain/check_test_discovery.py"})
    if ci_claim_is_affirmative:
        documented_targets.add("starter-pack/tests")
    ci_targets = {target for target, configured in configured_targets.items() if configured}
    check("README test targets match CI workflow", sorted(ci_targets ^ documented_targets), [])

# ---- rule 6: README issue-path command claims match the CLI
issues = re.search(r"^## Issues\n(.*?)(?=^## |\Z)", readme, re.DOTALL | re.MULTILINE)
check("found the README Issues section", issues is not None, True)
if issues:
    issue_text = " ".join(issues.group(1).split())
    expected_issue_text = (
        "`pr-chain auto` takes a free PR first, then builds a ready issue into a draft PR, and scouts if no issue is ready. "
        "Use `pr-chain issue <n>` to build one issue directly or `pr-chain scout` to scout directly. "
        "See [the operator guide](docs/OPERATOR.md#commands)."
    )
    supported_commands = set()
    main_function = next((node for node in cli_tree.body
                          if isinstance(node, ast.FunctionDef) and node.name == "main"), None)
    check("found the pr-chain CLI main function", main_function is not None, True)
    if main_function:
        for statement in main_function.body:
            if isinstance(statement, ast.For) and isinstance(statement.target, ast.Name):
                for child in statement.body:
                    call = child.value if isinstance(child, (ast.Assign, ast.Expr)) else None
                    if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                            and call.func.attr == "add_parser" and call.args
                            and isinstance(call.args[0], ast.Name)
                            and call.args[0].id == statement.target.id
                            and isinstance(statement.iter, (ast.Tuple, ast.List))):
                        supported_commands.update(
                            item.value for item in statement.iter.elts
                            if isinstance(item, ast.Constant) and isinstance(item.value, str)
                        )
            call = statement.value if isinstance(statement, (ast.Assign, ast.Expr)) else None
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "add_parser" and call.args
                    and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str)):
                supported_commands.add(call.args[0].value)
    issue_commands = set()
    if re.search(
            r"(?m)^`pr-chain auto` takes a free PR first, then builds a ready issue into a draft PR, "
            r"and scouts if no issue is ready\.", issues.group(1)):
        issue_commands.add("auto")
    if re.search(
            r"(?m)^Use `pr-chain issue <n>` to build one issue directly or `pr-chain scout` to scout directly\.",
            issues.group(1)):
        issue_commands.update({"issue", "scout"})
    required_commands = {"auto", "issue", "scout"}
    check("README issue commands match CLI",
          issue_text == expected_issue_text
          and sorted((required_commands - issue_commands) | (issue_commands - supported_commands)) == [], True)

# Keep the validated topics from reappearing elsewhere as conflicting README claims. The exact section checks above
# accept one canonical statement for each topic; this check makes an added statement under another heading fail too.
unvalidated_readme = readme
for heading in ("Issues", "Tests"):
    section = re.search(rf"(?ms)^## {heading}\n.*?(?=^## |\Z)", unvalidated_readme)
    if section:
        unvalidated_readme = unvalidated_readme.replace(section.group(), "", 1)
for pattern in (
        r"(?ms)^- The shipped `models\.json`.*?(?=^\s*-\s|\n\n|\Z)",
        r"(?ms)^- Reviewers run under.*?(?=^\s*-\s|\n\n|\Z)",
        r"(?m)^\| `\[agent\] require_sandbox` \|.*\|\n?",
):
    unvalidated_readme = re.sub(pattern, "", unvalidated_readme, count=1)
unvalidated_readme = unvalidated_readme.replace("Claude Code", "").replace("Codex CLI", "")
claim_topics = {
    "Codex",
    "Claude",
    "sandbox-exec",
    "bwrap",
    "require_sandbox",
    "post-run clean-worktree check",
    "starter-pack/tests",
    "pr-chain auto",
    "pr-chain issue",
    "pr-chain scout",
    *configured_commands,
}
extra_claim_topics = sorted(topic for topic in claim_topics if topic.casefold() in unvalidated_readme.casefold())
check("README repeats validated claim topics outside checked sections", extra_claim_topics, [])

print("\nFAILED: " + ", ".join(fails) if fails else "\nall docs claims checks passed")
sys.exit(1 if fails else 0)
