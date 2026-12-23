"""The staged-release probe rejects a legacy file it cannot convert beside (#474)."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROBE = """import sys
from pathlib import Path
chain_dir = Path(sys.argv[1])
sys.path.insert(0, str(chain_dir))
import config
config.configure_standalone()
"""


def main():
    with tempfile.TemporaryDirectory() as tmp:
        install = Path(tmp) / "install"
        install.mkdir()
        old = install / "pr-chain.toml"
        old.write_text('[repo]\nslug = "fixture/example"\n')
        install.chmod(0o555)
        assert not os.access(install, os.W_OK)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("KIT_", "PR_CHAIN_", "XDG_"))}
        env.update(HOME=tmp, PR_CHAIN_CONFIG=str(old))
        result = subprocess.run([sys.executable, "-B", "-c", PROBE, str(ROOT / "chain")], cwd=ROOT,
                                env=env, capture_output=True, text=True, timeout=30, check=False)
        install.chmod(0o755)
        assert result.returncode != 0, "compatibility probe accepted a destination that cannot be written"
        assert "writable" in result.stderr.lower(), result.stderr
        assert not (install / "config").exists()
        assert not (install / ".config-migration.lock").exists()
    print("unwritable legacy config target is rejected without writing beside it: ok")


if __name__ == "__main__":
    main()
