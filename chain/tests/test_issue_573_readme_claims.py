"""#573: README.md claims compared with the code and workflow."""
import fixture_config  # noqa: I001

import importlib
import inspect
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
shared_worker = importlib.import_module("chain.shared_worker")

README = (ROOT / "README.md").read_text(encoding="utf-8")


class ReadmeClaims(unittest.TestCase):
    def test_the_layout_lists_real_paths_and_every_folder(self):
        block = re.search(r"^## Layout\n+```\n(.*?)^```", README, re.MULTILINE | re.DOTALL).group(1)
        paths = re.findall(r"^(\S+)", block, re.MULTILINE)  # the lines that go on with a description start with a space
        documented = list(paths)
        top_level = {path.split("/", 1)[0] for path in paths}
        for row in block.splitlines():
            fields = row.split()
            if not fields:
                continue
            primary, *details = fields
            prefix = primary if primary.endswith("/") else ""
            for raw in details:
                token = raw.strip("`(),;")
                if not (
                    "/" in token
                    or token.endswith((".md", ".py", ".json", ".toml"))
                    or (prefix == "bin/" and re.fullmatch(r"[a-z][a-z0-9-]*", token))
                ):
                    continue
                if "/" in token and token.split("/", 1)[0] in top_level:
                    documented.append(token)
                elif prefix:
                    documented.append(prefix + token)
        self.assertEqual([path for path in documented if not (ROOT / path).exists()], [])
        files = subprocess.run(["git", "ls-files"], cwd=ROOT, text=True, capture_output=True, check=True).stdout.splitlines()
        self.assertEqual({file.split("/")[0] for file in files if "/" in file} - {path.split("/")[0] for path in paths}, set())

    def test_pr_chain_kit_inventory_matches_its_cli(self):
        layout = re.search(r"^## Layout\n+```\n(.*?)^```", README, re.MULTILINE | re.DOTALL).group(1)
        line = re.search(r"^pr_chain_kit/.*(?:\n +.*)*", layout, re.MULTILINE).group(0)
        documented = re.search(r"`pr-chain` command \(([^)]+)\)", line).group(1)
        documented = set(re.findall(r"[a-z][a-z0-9-]*", documented.split(";", 1)[0]))
        cli = (ROOT / "pr_chain_kit/cli.py").read_text(encoding="utf-8")
        usage = re.search(r'^USAGE = """(.*?)"""', cli, re.MULTILINE | re.DOTALL).group(1)
        available = set(re.findall(r"^  ([a-z][a-z0-9-]*)\b", usage, re.MULTILINE))
        self.assertIn("the rest goes to bin/pr-chain", line)
        self.assertEqual(documented, available - {"pick", "run"})

    def test_readme_names_the_issue_entry_points(self):
        issues = re.search(r"^## Issues\n(.*?)(?=^## )", README, re.MULTILINE | re.DOTALL).group(1)
        entry_points = set(re.findall(r"`pr-chain (auto|issue|scout)\b", issues))
        self.assertEqual(entry_points, {"auto", "issue", "scout"})

    def test_readme_test_inventory_covers_ci_targets(self):
        tests = re.search(r"^## Tests\n(.*?)(?=^## )", README, re.MULTILINE | re.DOTALL).group(1)
        ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        test_job = re.search(r"^  tests:\n(.*?)(?=^  [a-z][a-z0-9_-]*:\n|\Z)", ci,
                             re.MULTILINE | re.DOTALL).group(1)
        for claim in ("chain/tests/test_*.py", "chain/check_test_discovery.py", "starter-pack/tests"):
            with self.subTest(claim=claim):
                self.assertIn(claim, tests)
                self.assertEqual(claim in tests, claim in test_job)
        self.assertIn("pytest-only modules", tests)

    def test_require_sandbox_comments_match_the_host_only_guard(self):
        template = (ROOT / "pr-chain.toml").read_text(encoding="utf-8")
        self.assertIn("# With the host runner,", template)
        self.assertIn("# Container reviewers use Docker isolation", template)

        config = (ROOT / "chain/config.py").read_text(encoding="utf-8")
        assignment = next(line for line in config.splitlines() if "self.require_sandbox = require_sandbox" in line)
        self.assertIn("host-runner only", assignment)
        self.assertIn("container reviewers use Docker isolation", assignment)

        script = (ROOT / "bin/pr-chain").read_text(encoding="utf-8")
        dispatch = re.search(r"^def _run_shared_agent\b.*?(?=^def |\Z)", script, re.MULTILINE | re.DOTALL).group(0)
        call = dispatch.index("readonly_agent_command(")
        self.assertEqual(dispatch.count("readonly_agent_command("), 1)
        self.assertIn("if host_runner:", dispatch[:call])
        self.assertIn("# Host-runner reviewers:", script)
        self.assertIn("# Container reviewers use Docker isolation", script)

    def test_every_stage_and_the_command_it_runs_is_named(self):
        models = json.loads((ROOT / "chain/models.json").read_text(encoding="utf-8"))
        commands = json.loads((ROOT / "chain/commands.json").read_text(encoding="utf-8"))
        line = " ".join(re.search(r"^- The shipped `models\.json`.*?(?=^- )", README, re.MULTILINE | re.DOTALL).group(0).split())
        used = {value.removeprefix("cmd:") for value in models.values()}
        self.assertEqual(used - set(commands), set())
        self.assertEqual(len(used), 1, "README.md names one command for all stages")
        self.assertEqual({name for name in {*models, *used} if not re.search(rf"\b{name}\b", line)}, set())

    def test_every_sandbox_of_a_reviewer_is_named(self):
        policy = re.search(r"^READ_ONLY_POLICY = \((.*?)\)\n\n", (ROOT / "bin/pr-chain").read_text(encoding="utf-8"), re.MULTILINE | re.DOTALL).group(1)
        programs = re.findall(r'shutil\.which\("([^"]+)"\)', policy)
        self.assertEqual(len(programs), 2, "a new sandbox belongs in README.md too")
        self.assertEqual([name for name in [*programs, "clean-worktree check"] if name not in " ".join(README.split())], [])
        readme = " ".join(README.split())
        self.assertIn("With `host`, reviewers run", readme)
        self.assertIn("When neither is installed they refuse to start unless `[agent] require_sandbox = false`;", readme)
        self.assertIn("then only the post-run clean-worktree check guards", readme)
        self.assertIn("a reviewer that changed the worktree has its verdict thrown out", readme)

    def test_the_runner_that_is_the_default_and_what_it_needs(self):
        line = " ".join(re.search(r"^- Choose where agents run\..*?(?=^- )", README, re.MULTILINE | re.DOTALL).group(0).split())
        default = inspect.signature(shared_worker.current_runner_supported).parameters["runner_type"].default
        self.assertIn(f'The default, `[runner] type = "{default}"`, needs Linux with bubblewrap', line)
        with patch.object(shared_worker.sys, "platform", "darwin"):  # "On a Mac"
            with self.assertRaises(shared_worker.WorkerIsolationError):
                shared_worker.current_runner_supported(default)
            shared_worker.current_runner_supported("host")

    def test_the_merge_defaults_are_the_ones_of_the_code(self):
        table = dict(re.findall(
            r"^\| `(mode|max_base_age_hours|merge_bot_wait_seconds|merge_confirm_wait_seconds|batch_branch_prefix)` \| `([^`]+)` \|",
            README,
            re.MULTILINE,
        ))
        script = "import json, config; c = config.CFG; print(json.dumps([c.land_mode, c.max_base_age_hours, " \
                 "c.merge_bot_wait_seconds, c.merge_confirm_wait_seconds, c.batch_branch_prefix]))"
        env = {**os.environ, "PR_CHAIN_CONFIG": fixture_config.path(), "PYTHONPATH": str(ROOT / "chain")}
        said = subprocess.run([sys.executable, "-B", "-c", script], env=env, text=True, capture_output=True, check=True).stdout
        keys = ("mode", "max_base_age_hours", "merge_bot_wait_seconds", "merge_confirm_wait_seconds", "batch_branch_prefix")
        self.assertEqual([json.loads(table[key]) for key in keys], json.loads(said))


if __name__ == "__main__":
    unittest.main()
