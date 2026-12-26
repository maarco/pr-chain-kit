"""#573: five things README.md says are compared with the code. Everything else in it is for the reviewer to read."""
import fixture_config  # noqa: F401,I001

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
from chain import shared_worker  # noqa: E402

README = (ROOT / "README.md").read_text(encoding="utf-8")


class ReadmeClaims(unittest.TestCase):
    def test_the_layout_lists_real_paths_and_every_folder(self):
        block = re.search(r"^## Layout\n+```\n(.*?)^```", README, re.M | re.S).group(1)
        paths = re.findall(r"^(\S+)", block, re.M)  # the lines that go on with a description start with a space
        self.assertEqual([path for path in paths if not (ROOT / path).exists()], [])
        files = subprocess.run(["git", "ls-files"], cwd=ROOT, text=True, capture_output=True, check=True).stdout.splitlines()
        self.assertEqual({file.split("/")[0] for file in files if "/" in file} - {path.split("/")[0] for path in paths}, set())

    def test_every_stage_and_the_command_it_runs_is_named(self):
        models = json.loads((ROOT / "chain/models.json").read_text(encoding="utf-8"))
        commands = json.loads((ROOT / "chain/commands.json").read_text(encoding="utf-8"))
        line = " ".join(re.search(r"^- The shipped `models\.json`.*?(?=^- )", README, re.M | re.S).group(0).split())
        used = {value.removeprefix("cmd:") for value in models.values()}
        self.assertEqual(used - set(commands), set())
        self.assertEqual(len(used), 1, "README.md names one command for all stages")
        self.assertEqual({name for name in {*models, *used} if not re.search(rf"\b{name}\b", line)}, set())

    def test_every_sandbox_of_a_reviewer_is_named(self):
        policy = re.search(r"^READ_ONLY_POLICY = \((.*?)\)\n\n", (ROOT / "bin/pr-chain").read_text(encoding="utf-8"), re.M | re.S).group(1)
        programs = re.findall(r'shutil\.which\("([^"]+)"\)', policy)
        self.assertEqual(len(programs), 2, "a new sandbox belongs in README.md too")
        self.assertEqual([name for name in [*programs, "clean-worktree check"] if name not in " ".join(README.split())], [])

    def test_the_runner_that_is_the_default_and_what_it_needs(self):
        line = " ".join(re.search(r"^- Choose where agents run\..*?(?=^- )", README, re.M | re.S).group(0).split())
        default = inspect.signature(shared_worker.current_runner_supported).parameters["runner_type"].default
        self.assertIn(f'The default, `[runner] type = "{default}"`, needs Linux with bubblewrap', line)
        with patch.object(shared_worker.sys, "platform", "darwin"):  # "On a Mac"
            with self.assertRaises(shared_worker.WorkerIsolationError):
                shared_worker.current_runner_supported(default)
            shared_worker.current_runner_supported("host")

    def test_the_merge_defaults_are_the_ones_of_the_code(self):
        table = dict(re.findall(r"^\| `(mode|max_base_age_hours|batch_branch_prefix)` \| `([^`]+)` \|", README, re.M))
        script = "import json, config; c = config.CFG; print(json.dumps([c.land_mode, c.max_base_age_hours, c.batch_branch_prefix]))"
        env = {**os.environ, "PR_CHAIN_CONFIG": fixture_config.path(), "PYTHONPATH": str(ROOT / "chain")}
        said = subprocess.run([sys.executable, "-B", "-c", script], env=env, text=True, capture_output=True, check=True).stdout
        self.assertEqual([json.loads(table[key]) for key in ("mode", "max_base_age_hours", "batch_branch_prefix")], json.loads(said))


if __name__ == "__main__":
    unittest.main()
