"""Package imports must share the configured tuning table with plain-name chain modules."""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class PackageTuning(unittest.TestCase):
    def test_every_tuning_setting_is_documented_with_its_defaults(self):
        code = """
import re
import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root / "chain"))
sys.path.insert(0, str(root))
import chain.config as config
settings = getattr(config, "TUNING", None)
assert isinstance(settings, dict), "config.TUNING is missing"
toml = (root / "pr-chain.toml").read_text(encoding="utf-8")
section = toml.split("[tuning]", 1)[1].split("\\n[", 1)[0]
documented_names = {match.group(1) for match in re.finditer(r"^# ([a-z][a-z0-9_]*) = ", section, re.M)}
assert documented_names == set(settings), f"TOML setting mismatch: {set(settings) ^ documented_names}"
docs = (root / "docs" / "OPERATOR.md").read_text(encoding="utf-8").split("## Tuning settings", 1)[1]
for name, (default, low, high, unit, help_text) in settings.items():
    comment = f"# {name} = {default}  # {help_text}"
    row = f"| `{name}` | {default} | {low} to {high} | {unit} | {help_text} |"
    assert comment in section, f"TOML comment missing or stale: {name}"
    assert row in docs, f"operator documentation row missing or stale: {name}"
"""
        result = subprocess.run([sys.executable, "-c", code, str(ROOT)], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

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

    def test_package_import_preserves_a_foreign_top_level_config(self):
        code = """
import importlib
import sys
import types
sys.path.insert(0, sys.argv[1])
foreign = types.ModuleType("config")
foreign.marker = "host-config"
sys.modules["config"] = foreign
package_config = importlib.import_module("chain.config")
host_config = importlib.import_module("config")
assert host_config is foreign, "chain import replaced the host's config module"
assert package_config is not foreign
"""
        result = subprocess.run([sys.executable, "-c", code, str(ROOT)], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
