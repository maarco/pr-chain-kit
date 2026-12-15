"""Repository slugs must have a string value in both configuration entry points."""
import importlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "chain"))
config = importlib.import_module("config")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        for value in (123, 0, False, [], {}, None):
            try:
                config.configure({"repo": {"slug": value}}, tmp)
            except SystemExit as exc:
                assert str(exc) == "pr-chain.toml [repo] slug must be a string"
            else:
                raise AssertionError(f"accepted invalid slug: {value!r}")
        for settings, expected in (({}, ""), ({"repo": {"slug": ""}}, ""),
                                   ({"repo": {"slug": "owner/name"}}, "owner/name"),
                                   ({"repo": {"slug": "é/名"}}, "é/名")):
            assert config.configure(settings, tmp).slug == expected
        path = Path(tmp) / "config.toml"
        path.write_text("[repo]\nslug = 123\n", encoding="utf-8")
        env = {**os.environ, "PR_CHAIN_CONFIG": str(path), "PYTHONPATH": str(ROOT / "chain")}
        env.pop("KIT_REPO", None)
        result = subprocess.run([sys.executable, "-B", "-c", "import config; config.configure_standalone()"],
                                env=env, capture_output=True, text=True, check=False)
        assert result.returncode != 0
        assert result.stderr == "pr-chain.toml [repo] slug must be a string\n", result.stderr
        env["KIT_REPO"] = "owner/name"
        result = subprocess.run([sys.executable, "-B", "-c", "import config; assert config.configure_standalone().slug == 'owner/name'"],
                                env=env, capture_output=True, text=True, check=False)
        assert result.returncode == 0, result.stderr
    print("repo slug config: invalid values rejected and valid values load: ok")


if __name__ == "__main__":
    main()
