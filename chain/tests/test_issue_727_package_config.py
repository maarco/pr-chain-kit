"""Package imports must share the configured tuning table with plain-name chain modules."""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chain import config as package_config  # noqa: E402
from chain import container_egress  # noqa: E402


class PackageTuning(unittest.TestCase):
    def test_configured_timeout_reaches_container_command(self):
        network = container_egress.DockerEgressNetwork("docker", "image", "none", [])
        completed = subprocess.CompletedProcess(["docker", "version"], 0, "", "")
        with patch.dict(package_config.CFG.tuning, {"container_command_timeout_seconds": 17}):
            with patch.object(container_egress.subprocess, "run", return_value=completed) as run:
                network._run(["docker", "version"])
        self.assertEqual(run.call_args.kwargs["timeout"], 17)


if __name__ == "__main__":
    unittest.main()
