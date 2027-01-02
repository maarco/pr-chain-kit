"""Split workflow templates must preserve machine failure retries (#612)."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from template_config import copy_template

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
import chain_engine  # noqa: E402

TEMPLATE_DIR = ROOT / "docs/specs/github-coordination/proposed"
CONFIG_CHECK = ROOT / "bin/pr-chain-check-config"
AGENT_NODES = ("fix", "ui_fix", "land_fix", "redesign")
INTENDED_TEMPLATE_OUTCOME_OMISSIONS = frozenset()


class MachineFailureWorkflowTest(unittest.TestCase):
    def test_split_template_routes_review_thread_landing_outcomes(self):
        template = json.loads((TEMPLATE_DIR / "workflow.json").read_text(encoding="utf-8"))
        expected = {
            "threads_changed": "round",
            "threads_needs_person": "NEEDS-PERSON",
            "threads_failed": "RECOVERY-RETRY",
        }

        self.assertEqual(
            {outcome: template["nodes"]["land"]["next"].get(outcome) for outcome in expected},
            expected,
        )

    def test_split_template_preserves_every_chain_outcome(self):
        base = json.loads((ROOT / "chain/flow.json").read_text(encoding="utf-8"))
        template = json.loads((TEMPLATE_DIR / "workflow.json").read_text(encoding="utf-8"))
        missing = []

        for name, base_node in base["nodes"].items():
            template_node = template["nodes"].get(name)
            if template_node is None:
                missing.append(f"{name} (node missing)")
                continue
            template_routes = template_node.get("next", {})
            for outcome in base_node.get("next", {}):
                if (outcome not in template_routes
                        and (name, outcome) not in INTENDED_TEMPLATE_OUTCOME_OMISSIONS):
                    missing.append(f"{name}.{outcome}")

        self.assertEqual(missing, [])

    def test_agent_machine_failure_routes_to_recovery_retry(self):
        template = json.loads((TEMPLATE_DIR / "workflow.json").read_text(encoding="utf-8"))

        for name in AGENT_NODES:
            with self.subTest(node=name):
                self.assertEqual(
                    template["nodes"][name]["next"].get("machine_failure"),
                    "RECOVERY-RETRY",
                )

    def check_config(self, directory, route):
        """Run the config check on a copy of the template whose agent nodes have this machine_failure route (None: no route)."""
        config_dir = Path(directory) / "config"
        copy_template(config_dir)
        path = config_dir / "workflow.json"
        workflow = json.loads(path.read_text(encoding="utf-8"))
        for name in AGENT_NODES:
            workflow["nodes"][name]["next"].pop("machine_failure")
            if route:
                workflow["nodes"][name]["next"]["machine_failure"] = route
        path.write_text(json.dumps(workflow), encoding="utf-8")
        result = subprocess.run([sys.executable, str(CONFIG_CHECK), str(config_dir / "config.example.json")],
                                capture_output=True, check=False, text=True)
        return workflow, result

    def test_workflow_saved_before_the_route_existed_still_loads_and_retries(self):
        with tempfile.TemporaryDirectory() as directory:
            workflow, result = self.check_config(directory, None)
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = json.dumps(workflow)
        with mock.patch.object(chain_engine.config, "SHARED_CONFIG", {"workflow": workflow}):
            flow = chain_engine.load_flow()
        for name in AGENT_NODES:
            with self.subTest(node=name):
                self.assertEqual(flow["nodes"][name]["next"].get("machine_failure"), "RECOVERY-RETRY")
        self.assertEqual(json.dumps(workflow), saved, "the saved workflow is part of every checkpoint's fingerprint")

    def test_config_check_rejects_another_target(self):
        with tempfile.TemporaryDirectory() as directory:
            _, result = self.check_config(directory, "RESTING")
        self.assertNotEqual(result.returncode, 0)
        for name in AGENT_NODES:
            self.assertIn(f"{name}.machine_failure", result.stderr)


if __name__ == "__main__":
    unittest.main()
