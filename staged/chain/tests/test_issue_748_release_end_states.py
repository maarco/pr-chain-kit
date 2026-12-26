"""#748: what an end state means to the program comes from the release, not from a workflow.json saved long ago."""
import fixture_config  # noqa: I001
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
os.environ["PR_CHAIN_CONFIG"] = fixture_config.path()
loader = importlib.machinery.SourceFileLoader("issue748_chain", str(ROOT / "bin/pr-chain"))
pc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(pc)
engine = pc.chain_engine

STOCK = json.loads((ROOT / "chain/flow.json").read_text(encoding="utf-8"))
TEMPLATE = json.loads((ROOT / "docs/specs/github-coordination/proposed/workflow.json").read_text(encoding="utf-8"))
SAVED_BEFORE_577 = {"group": "waiting", "exit_by": "automatic retry after connectivity or safe reconciliation"}


def saved_workflow():
    """The shipped workflow as an installation from before #577 saved it."""
    flow = json.loads(json.dumps(TEMPLATE))
    flow["end_states"]["RECOVERY-RETRY"] = dict(SAVED_BEFORE_577)
    return flow


def load(flow):
    with patch.object(engine.config, "SHARED_CONFIG", {"workflow": flow}):
        return engine.load_flow()


class ReleaseEndStates(unittest.TestCase):
    def test_old_saved_workflow_retries_every_state_the_release_retries(self):
        saved = saved_workflow()
        before = json.dumps(saved)
        ends = load(saved)["end_states"]
        self.assertEqual({k for k, v in STOCK["end_states"].items() if v.get("retryable")} -
                         {k for k, v in ends.items() if v.get("retryable")}, set())
        self.assertEqual(ends["RECOVERY-RETRY"]["group"], STOCK["end_states"]["RECOVERY-RETRY"]["group"])
        self.assertEqual(json.dumps(saved), before, "the saved workflow is part of every checkpoint's fingerprint")

    def test_states_only_the_shipped_template_has_follow_the_release_too(self):
        saved = saved_workflow()
        del saved["end_states"]["BUILD-ERROR"]["retryable"]
        self.assertTrue(load(saved)["end_states"]["BUILD-ERROR"]["retryable"])

    def test_the_release_also_decides_that_a_state_is_not_retried(self):
        saved = saved_workflow()
        saved["end_states"]["NEEDS-PERSON"]["retryable"] = True
        self.assertNotIn("retryable", load(saved)["end_states"]["NEEDS-PERSON"])

    def test_saved_texts_labels_and_own_states_stay(self):
        saved = saved_workflow()
        saved["end_states"]["RESTING"].update(label="chain/own-name", means="own words")
        saved["end_states"]["OWN-STATE"] = {"group": "parked", "retryable": True}
        ends = load(saved)["end_states"]
        self.assertEqual((ends["RESTING"]["label"], ends["RESTING"]["means"]), ("chain/own-name", "own words"))
        self.assertEqual(ends["OWN-STATE"], {"group": "parked", "retryable": True})

    def test_shipped_template_and_stock_flow_agree_on_every_end_state(self):
        for name, stock in STOCK["end_states"].items():
            with self.subTest(state=name):
                shipped = TEMPLATE["end_states"][name]
                self.assertEqual([shipped.get(f) for f in ("group", "retryable")],
                                 [stock.get(f) for f in ("group", "retryable")])

    def test_doctor_names_what_the_saved_workflow_does_differently(self):
        saved = saved_workflow()
        saved["limits"] = json.loads(json.dumps(STOCK["limits"]))
        saved["limits"]["head_min_age_minutes"]["value"] = 45
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            with (patch.object(pc.config, "SHARED_CONFIG", {"workflow": saved}), patch.object(pc, "WORK", work),
                  patch.object(pc, "DOCTOR", work / "doctor.json"), patch.object(pc, "gh_client", side_effect=OSError("offline")),
                  patch.object(pc, "loop_alive", return_value=True), patch.object(pc, "run_janitor"),
                  patch.object(pc, "build_history", return_value=[])):
                rows = [r for r in pc.doctor() if r["kind"] == "workflow-differs"]
                self.assertEqual(len(rows), 1)
                self.assertIn("RECOVERY-RETRY.retryable", rows[0]["what"])
                self.assertIn("head_min_age_minutes 45 (release 5)", rows[0]["what"])
                saved["end_states"], saved["limits"] = TEMPLATE["end_states"], STOCK["limits"]
                self.assertEqual([r for r in pc.doctor() if r["kind"] == "workflow-differs"], [])

    def test_doctor_reports_missing_release_states_and_limits(self):
        saved = json.loads(json.dumps(STOCK))
        del saved["end_states"]["RECOVERY-RETRY"]
        missing_limit = next(iter(saved["limits"]))
        del saved["limits"][missing_limit]

        differences = engine.workflow_differences(saved)

        self.assertTrue(any("RECOVERY-RETRY" in item for item in differences))
        self.assertTrue(any(f"limit {missing_limit}" in item for item in differences))


if __name__ == "__main__":
    unittest.main()
