"""Split workflow templates must preserve machine failure retries (#612)."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from template_config import copy_template

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_DIR = ROOT / "docs/specs/github-coordination/proposed"
CONFIG_CHECK = ROOT / "bin/pr-chain-check-config"
AGENT_NODES = ("fix", "ui_fix", "land_fix", "redesign")
INTENDED_TEMPLATE_OUTCOME_OMISSIONS = frozenset()


class MachineFailureWorkflowTest(unittest.TestCase):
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

    def test_config_check_rejects_existing_workflow_missing_route(self):
        source = json.loads((TEMPLATE_DIR / "workflow.json").read_text(encoding="utf-8"))
        for agent_name in AGENT_NODES:
            source["nodes"][agent_name]["next"]["machine_failure"] = "RECOVERY-RETRY"

        for name in AGENT_NODES:
            with self.subTest(node=name), tempfile.TemporaryDirectory() as directory:
                config = Path(directory) / "config"
                copy_template(config)
                workflow = json.loads(json.dumps(source))
                del workflow["nodes"][name]["next"]["machine_failure"]
                (config / "workflow.json").write_text(json.dumps(workflow), encoding="utf-8")

                result = subprocess.run(
                    [sys.executable, str(CONFIG_CHECK), str(config / "config.example.json")],
                    capture_output=True,
                    check=False,
                    text=True,
                )

                self.assertNotEqual(result.returncode, 0, name)
                self.assertIn(f"{name}.machine_failure", result.stderr)


if __name__ == "__main__":
    unittest.main()
