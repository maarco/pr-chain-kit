"""The hardcoded-value guard catches deadline arithmetic and zero-valued limits."""
import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain" / "tests"))
from test_issue_727_tuning import scan  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
