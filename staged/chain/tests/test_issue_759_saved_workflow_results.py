"""A workflow saved before a release had a step result gets that result when it is loaded (#759)."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
import chain_engine  # noqa: E402

TEMPLATE = ROOT / "docs/specs/github-coordination/proposed/workflow.json"


class SavedWorkflowResults(unittest.TestCase):
    def load(self, workflow):
        saved = json.dumps(workflow)
        with mock.patch.object(chain_engine.config, "SHARED_CONFIG", {"workflow": workflow}):
            flow = chain_engine.load_flow()
        self.assertEqual(json.dumps(workflow), saved, "the saved workflow is part of every checkpoint's fingerprint")
        self.assertEqual(chain_engine.check(flow), [])
        return flow["nodes"]["ci_red"]["next"]

    def setUp(self):
        self.workflow = json.loads(TEMPLATE.read_text(encoding="utf-8"))
        self.saved = self.workflow["nodes"]["ci_red"]["next"]
        self.saved.pop("resource_hold", None)
        self.saved.pop("behind", None)

    def test_results_of_this_release_are_added(self):
        routes = self.load(self.workflow)
        self.assertEqual(routes.get("resource_hold"), "NEEDS-PERSON")
        self.assertEqual(routes.get("behind"), "MAIN-MOVING")

    def test_a_route_the_owner_changed_stays(self):
        self.saved["behind"] = "RESTING"
        self.assertEqual(self.load(self.workflow)["behind"], "RESTING")

    def test_a_result_whose_target_the_saved_workflow_lacks_is_left_out(self):
        steps = self.workflow["nodes"]
        self.workflow["end_states"].pop("MAIN-MOVING")
        for step in steps.values():
            step["next"] = {result: "RESTING" if target == "MAIN-MOVING" else target for result, target in step["next"].items()}
            if step.get("on_limit") == "MAIN-MOVING":
                step["on_limit"] = "RESTING"
        self.assertNotIn("behind", self.load(self.workflow))


if __name__ == "__main__":
    unittest.main()
