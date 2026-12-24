"""Package imports must share the configured tuning table with plain-name chain modules."""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class PackageTuning(unittest.TestCase):
    def test_configured_timeout_reaches_container_command(self):
        code = """
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import chain.config as package_config
from chain.container_egress import DockerEgressNetwork
package_config.CFG.tuning["container_command_timeout_seconds"] = 17
network = DockerEgressNetwork("docker", "image", "none", [])
with patch("chain.container_egress.subprocess.run", return_value=SimpleNamespace(returncode=0, stderr="", stdout="")) as run:
    network._run(["docker", "version"])
assert run.call_args.kwargs["timeout"] == 17, f"expected 17, got {run.call_args.kwargs['timeout']}"
"""
        result = subprocess.run([sys.executable, "-c", code, str(ROOT)], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_foreign_top_level_config_does_not_break_package_imports(self):
        code = """
import sys
import types
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
sys.modules["config"] = types.ModuleType("config")
import chain.config
from chain.container_egress import DockerEgressNetwork
network = DockerEgressNetwork("docker", "image", "none", [])
with patch("chain.container_egress.subprocess.run", return_value=SimpleNamespace(returncode=0, stderr="", stdout="")):
    network._run(["docker", "version"])
"""
        result = subprocess.run([sys.executable, "-c", code, str(ROOT)], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
