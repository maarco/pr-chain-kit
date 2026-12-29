"""The hardcoded-value guard catches deadline arithmetic and zero-valued limits."""
import ast
import importlib
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain" / "tests"))
tuning = importlib.import_module("test_issue_727_tuning")
scan = tuning.scan


class SourceGuard(unittest.TestCase):
    def test_deadline_addend_is_reported(self):
        source = "def wait_for_result():\n    deadline = time.monotonic() + 120\n"
        self.assertIn((2, "deadline addend=120"), scan(source))

    def test_zero_valued_cap_is_reported(self):
        self.assertIn((1, "TRANSIENT_CAP=0"), scan("TRANSIENT_CAP = 0\n"))

    def test_nested_fallback_timeout_and_deadline_literals_are_reported(self):
        source = (
            "def fetch(timeout=None):\n"
            "    run(timeout=timeout or 30)\n"
            "def wait_for_result(timeout=None):\n"
            "    deadline = time.monotonic() + (timeout or 120)\n"
        )
        found = scan(source)
        self.assertIn((2, "timeout=30"), found)
        self.assertIn((4, "deadline addend=120"), found)

    def test_nested_zero_cap_fallback_is_reported(self):
        source = "TRANSIENT_CAP = configured_cap or 0\n"
        self.assertIn((1, "TRANSIENT_CAP addend=0"), scan(source))

    def test_numeric_values_in_nested_tuning_mappings_are_reported(self):
        source = (
            'TIMEOUTS = {"api": 30, "nested": {"write": configured or 45}}\n'
            'TRANSIENT_CAPS = {"default": configured_cap or 0}\n'
        )
        found = set(scan(source))
        self.assertIn((1, "TIMEOUTS addend=30"), found)
        self.assertIn((1, "TIMEOUTS addend=45"), found)
        self.assertIn((2, "TRANSIENT_CAPS addend=0"), found)

    def test_tuning_named_mapping_keys_and_subscripts_are_reported(self):
        source = 'settings = {"timeout": 30, "retry_cap": 0}\nsettings["wait_seconds"] = 45\n'
        found = set(scan(source))
        self.assertIn((1, "timeout=30"), found)
        self.assertIn((1, "retry_cap=0"), found)
        self.assertIn((2, "wait_seconds=45"), found)

    def test_literals_inside_wrappers_are_reported_in_tuning_contexts(self):
        source = (
            "time.sleep(float(30))\n"
            "run(timeout=int(45))\n"
            "deadline = time.monotonic() + float(120)\n"
            "TRANSIENT_CAP = int(5)\n"
        )
        found = set(scan(source))
        self.assertIn((1, "sleep=30"), found)
        self.assertIn((2, "timeout=45"), found)
        self.assertIn((3, "deadline addend=120"), found)
        self.assertIn((4, "TRANSIENT_CAP addend=5"), found)

    def test_numeric_strings_inside_wrappers_are_reported(self):
        cases = (
            ('run(timeout=int("30"))\n', "timeout"),
            ('time.sleep(float("45"))\n', "sleep"),
            ('deadline = time.monotonic() + int("120")\n', "deadline addend"),
            ('TRANSIENT_CAP = int("0")\n', "TRANSIENT_CAP addend"),
            ('timeout = settings.get("timeout", int("60"))\n', "timeout addend"),
        )
        for source, label in cases:
            with self.subTest(label=label):
                self.assertTrue(any(what.startswith(f"{label}=") for _, what in scan(source)), scan(source))

    def test_numeric_strings_inside_nested_calls_are_reported(self):
        cases = (
            ('run(timeout=coerce("70"))\n', "timeout"),
            ('deadline = time.monotonic() + coerce("150")\n', "deadline addend"),
            ('timeout = settings.get("timeout", coerce("60"))\n', "timeout addend"),
        )
        for source, label in cases:
            with self.subTest(label=label):
                self.assertTrue(any(what.startswith(f"{label}=") for _, what in scan(source)), scan(source))

    def test_mapping_defaults_are_reported_in_tuning_contexts(self):
        cases = (
            (
                'def fetch(settings):\n    timeout = settings.get("timeout", 30)\n',
                (2, "timeout addend=30"),
            ),
            (
                'def fetch(settings):\n    run(timeout=settings.get("timeout", 30))\n',
                (2, "timeout=30"),
            ),
            (
                'def wait(settings):\n    deadline = time.monotonic() + settings.get("timeout", 120)\n',
                (2, "deadline addend=120"),
            ),
        )
        for source, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, scan(source))

    def test_positional_timing_call_literals_are_reported(self):
        cases = (
            ("asyncio.wait_for(fetch(), 30)\n", (1, "wait_for=30")),
            ("threading.Timer(45, callback)\n", (1, "Timer=45")),
            ("asyncio.timeout(60)\n", (1, "timeout=60")),
        )
        for source, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, scan(source))

    def test_imported_standard_library_timeout_positions_are_reported(self):
        source = (
            "import socket as net\n"
            "import select\n"
            "from urllib.request import urlopen as fetch_url\n"
            "net.create_connection(address, 30)\n"
            "select.select(readers, writers, errors, 45)\n"
            "fetch_url(url, None, 60)\n"
        )
        found = set(scan(source))
        self.assertIn((4, "timeout=30"), found)
        self.assertIn((5, "timeout=45"), found)
        self.assertIn((6, "timeout=60"), found)

    def test_imported_project_timeout_parameter_is_reported(self):
        source = "from github import run as run_gh\nrun_gh(['api'], None, None, False, 30)\n"
        self.assertIn((2, "timeout=30"), scan(source))

    def test_a_fixed_literal_only_exempts_its_existing_occurrence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "chain" / "container_egress.py"
            path.parent.mkdir()
            path.write_text(
                "def known_safe_stop():\n    client.call(timeout=2)\n"
                "def new_network_limit():\n    client.call(timeout=2)\n",
                encoding="utf-8",
            )
            count_patch = patch.object(tuning, "FIXED_COUNTS", {}) \
                if hasattr(tuning, "FIXED_COUNTS") else nullcontext()
            with (patch.object(tuning, "ROOT", root), patch.object(tuning, "SCANNED", ("chain/*.py",)),
                  patch.object(tuning, "FIXED", {("chain/container_egress.py", "timeout=2"): "known safe stop wait"}),
                  count_patch, self.assertRaises(AssertionError)):
                tuning.EveryNumberIsASetting().test_source_holds_no_hidden_number()

    def test_a_fixed_literal_cannot_move_within_the_same_scope(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "chain" / "container_egress.py"
            path.parent.mkdir()
            original = "def known_safe_stop():\n    client.call(timeout=2)\n"
            context = scan(original, include_context=True)[0][2]
            path.write_text(
                "def known_safe_stop():\n    pass\n    client.call(timeout=2)\n",
                encoding="utf-8",
            )
            fixed_sites = {("chain/container_egress.py", "timeout=2"): {context: 1}}
            with (patch.object(tuning, "ROOT", root), patch.object(tuning, "SCANNED", ("chain/*.py",)),
                  patch.object(tuning, "FIXED", {("chain/container_egress.py", "timeout=2"): "known stop"}),
                  patch.object(tuning, "FIXED_CONTEXTS", fixed_sites, create=True),
                  self.assertRaises(AssertionError)):
                tuning.EveryNumberIsASetting().test_source_holds_no_hidden_number()

    def test_local_timeout_parameter_positional_literal_is_reported(self):
        source = "def fetch(timeout):\n    return timeout\nfetch(30)\n"
        self.assertIn((3, "timeout=30"), scan(source))

    def test_nested_imported_timeout_call_is_reported(self):
        source = (
            "def fetch_page(url):\n"
            "    from urllib.request import urlopen as fetch_url\n"
            "    fetch_url(url, None, 30)\n"
        )
        self.assertIn((3, "timeout=30"), scan(source))

    def test_local_method_timeout_parameter_positional_literal_is_reported(self):
        source = (
            "class Client:\n"
            "    def fetch(self, timeout):\n"
            "        return timeout\n"
            "    def run(self):\n"
            "        self.fetch(30)\n"
        )
        self.assertIn((5, "timeout=30"), scan(source))

    def test_positional_concurrency_capacity_literals_are_reported(self):
        cases = (
            ("concurrent.futures.ThreadPoolExecutor(30)\n", (1, "ThreadPoolExecutor=30")),
            ("asyncio.Semaphore(8)\n", (1, "Semaphore=8")),
            ("asyncio.Queue(25)\n", (1, "Queue=25")),
            ("threading.Barrier(4)\n", (1, "Barrier=4")),
        )
        for source, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, scan(source))

    def test_aliased_positional_concurrency_capacity_literals_are_reported(self):
        cases = (
            ("from asyncio import Semaphore as Limit\nLimit(8)\n", (2, "Limit=8")),
            ("from queue import Queue as WorkQueue\nWorkQueue(25)\n", (2, "WorkQueue=25")),
            ("from asyncio import Semaphore\nCapacity = Semaphore\nCapacity(9)\n", (3, "Capacity=9")),
        )
        for source, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, scan(source))

    def test_container_controller_grace_uses_worker_stop_setting(self):
        tree = ast.parse((ROOT / "bin" / "pr-chain").read_text(encoding="utf-8"))
        assignment = next(node for node in ast.walk(tree)
                          if isinstance(node, ast.Assign)
                          and any(isinstance(target, ast.Name) and target.id == "controller_wait_timeout"
                                  for target in node.targets))
        setting_names = [ast.literal_eval(node.args[0]) for node in ast.walk(assignment.value)
                         if isinstance(node, ast.Call) and ast.unparse(node.func) == "config.tune"
                         and node.args and isinstance(node.args[0], ast.Constant)]
        self.assertIn("worker_stop_timeout_seconds", setting_names)

    def test_imported_project_class_method_timeout_is_reported(self):
        source = "from chain.runners import SSHRunner as Runner\nRunner.run(None, \"cmd\", \".\", {}, 30)\n"
        self.assertIn((2, "timeout=30"), scan(source))

    def test_imported_project_instance_method_timeout_is_reported(self):
        source = ("from chain.runners import SSHRunner as Runner\n"
                  "runner = Runner([], None)\n"
                  "runner.run(\"cmd\", \".\", {}, 30)\n")
        self.assertIn((3, "timeout=30"), scan(source))

    def test_statistically_resolved_getattr_timeout_calls_are_reported(self):
        source = (
            "import asyncio\n"
            "wait = getattr(asyncio, 'wait_for')\n"
            "wait(task, 30)\n"
            "getattr(asyncio, 'wait_for')(task, 45)\n"
        )
        found = set(scan(source))
        self.assertIn((3, "timeout=30"), found)
        self.assertIn((4, "timeout=45"), found)

    def test_timeout_alias_assigned_to_an_unrelated_name_is_reported(self):
        source = (
            "import asyncio\n"
            "async def run():\n"
            "    budget = 30\n"
            "    await asyncio.wait_for(fetch(), budget)\n"
        )
        self.assertIn((4, "wait_for=30"), scan(source))
        keyword_source = "budget = 30\nhttpx.get(url, timeout=budget)\n"
        self.assertIn((2, "timeout=30"), scan(keyword_source))

    def test_numeric_tuning_expression_factors_are_reported(self):
        source = "timeout = 30 * TUNING_UNIT\nrun(timeout=45 * TUNING_UNIT)\n"
        found = set(scan(source))
        self.assertIn((1, "timeout addend=30"), found)
        self.assertIn((2, "timeout=45"), found)

    def test_timeout_in_embedded_python_command_is_reported(self):
        source = '''probe = ["python3", "-c", "import socket; socket.create_connection(('127.0.0.1', 3128), timeout=30)"]\n'''
        self.assertIn((1, "timeout=30"), scan(source))

    def test_executable_timeout_arguments_are_reported(self):
        cases = (
            ('subprocess.run(["timeout", "30", "true"])\n', (1, "timeout=30")),
            ('from subprocess import run as execute\nexecute(["timeout", "40", "true"])\n',
             (2, "timeout=40")),
            ('subprocess.run("timeout --signal=TERM 45s true", shell=True)\n', (1, "timeout=45s")),
            ('command = ["timeout", str(30), "true"]\nsubprocess.run(command)\n', (2, "timeout=30")),
            ('import shlex\ncommand = shlex.split("timeout 35 true")\nsubprocess.run(command)\n',
             (3, "timeout=35")),
            ('subprocess.run(["timeout", "--kill-after", "5s", "30s", "true"])\n',
             (1, "kill-after=5s")),
            ('subprocess.run(["timeout", "--kill-after", "5s", "30s", "true"])\n',
             (1, "timeout=30s")),
            ('subprocess.run(["bash", "-c", "timeout --signal=TERM 50s true"])\n', (1, "timeout=50s")),
            ('subprocess.run(["curl", "--max-time", "60", "https://example.invalid"])\n',
             (1, "max-time=60")),
            ('subprocess.run(["sleep", "5"])\n', (1, "sleep=5")),
        )
        for source, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, scan(source))

    def test_executable_timeout_in_concatenated_argv_is_reported(self):
        source = 'command = ["timeout"] + ["30", "true"]\nsubprocess.run(command)\n'
        self.assertIn((2, "timeout=30"), scan(source))

    def test_executable_timeouts_in_statically_expanded_argv_are_reported(self):
        cases = (
            ('subprocess.run(["timeout", *["30", "true"]])\n', (1, "timeout=30")),
            ('parts = ["40", "true"]\nsubprocess.run(["timeout", *parts])\n', (2, "timeout=40")),
            ('subprocess.run(["timeout", *("45 true").split()])\n', (1, "timeout=45")),
        )
        for source, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, scan(source))

    def test_executable_timeout_passed_to_local_runner_wrapper_is_reported(self):
        source = (
            "def launch(command):\n"
            "    subprocess.run(command)\n"
            'launch(["timeout", "30", "true"])\n'
        )
        self.assertIn((3, "timeout=30"), scan(source))

    def test_executable_timeout_is_resolved_through_wrapper_arguments(self):
        source = (
            "def launch(seconds):\n"
            '    subprocess.run(["timeout", str(seconds), "true"])\n'
            "launch(30)\n"
        )
        self.assertIn((2, "timeout=30"), scan(source))

    def test_executable_timeouts_in_mutated_argv_are_reported(self):
        cases = (
            ('command = ["timeout"]\ncommand += ["30", "true"]\nsubprocess.run(command)\n',
             (3, "timeout=30")),
            ('command = ["timeout"]\ncommand.extend(["40", "true"])\nsubprocess.run(command)\n',
             (3, "timeout=40")),
            ('command = ["timeout"]\ncommand.append("50")\ncommand.append("true")\nsubprocess.run(command)\n',
             (4, "timeout=50")),
            ('command = ["timeout"]\ncommand.insert(1, "60")\nsubprocess.run(command)\n',
             (3, "timeout=60")),
            ('command = ["timeout"]\ncommand = command + ["70", "true"]\nsubprocess.run(command)\n',
             (3, "timeout=70")),
            ('command = ["timeout"]\nargv = command\nargv.extend(["80", "true"])\nsubprocess.run(command)\n',
             (4, "timeout=80")),
            ('command = ["timeout", "90", "true"]\nasyncio.create_subprocess_exec(*command)\n',
             (2, "timeout=90")),
        )
        for source, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, scan(source))

    def test_executable_timeouts_survive_branch_and_copy_argv_builders(self):
        cases = (
            (('command = ["true"]\nif condition:\n    command = ["timeout", "30", "true"]\n'
              'else:\n    command = ["true"]\nsubprocess.run(command)\n'), (6, "timeout=30")),
            (('command = ["timeout"]\ncommand = command.copy()\ncommand.append("40")\n'
              'command.append("true")\nsubprocess.run(command)\n'), (5, "timeout=40")),
            (('command = ["timeout"]\ncommand = list(command)\ncommand.extend(["50", "true"])\n'
              'subprocess.run(command)\n'), (4, "timeout=50")),
            ('command = ["timeout", "true"]\ncommand[1] = "60"\nsubprocess.run(command)\n',
             (3, "timeout=60")),
            ('command = ["timeout", "true"]\ncommand[1:1] = ["70"]\nsubprocess.run(command)\n',
             (3, "timeout=70")),
        )
        for source, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, scan(source))

    def test_executable_timeouts_in_conditional_argv_expressions_are_reported(self):
        cases = (
            (('command = ["timeout", "30", "true"] if condition else ["true"]\n'
              'subprocess.run(command)\n'), (2, "timeout=30")),
            (('command = condition and ["timeout", "40", "true"]\n'
              'subprocess.run(command)\n'), (2, "timeout=40")),
        )
        for source, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, scan(source))

    def test_fixed_literal_allowance_does_not_move_to_an_unrelated_site(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "chain" / "container_egress.py"
            path.parent.mkdir()
            path.write_text("def new_unrelated_limit():\n    client.call(timeout=2)\n", encoding="utf-8")
            fixed_sites = {("chain/container_egress.py", "timeout=2"): {"known_safe_stop": 1}}
            with (patch.object(tuning, "ROOT", root), patch.object(tuning, "SCANNED", ("chain/*.py",)),
                  patch.object(tuning, "FIXED", {("chain/container_egress.py", "timeout=2"): "known safe stop"}),
                  patch.object(tuning, "FIXED_COUNTS", {}, create=True),
                  patch.object(tuning, "FIXED_CONTEXTS", fixed_sites, create=True),
                  self.assertRaises(AssertionError)):
                tuning.EveryNumberIsASetting().test_source_holds_no_hidden_number()

    def test_configured_container_probe_timeout_reaches_the_socket_command(self):
        from container_egress import DockerEgressNetwork

        network = DockerEgressNetwork("docker", "image", "none", [])
        with patch.dict(tuning.config.CFG.tuning, {"container_probe_timeout_seconds": 4}), \
                patch.object(network, "_run") as run:
            network._wait_ready()
        self.assertIn("timeout=4", run.call_args.args[0][-1])


if __name__ == "__main__":
    unittest.main()
