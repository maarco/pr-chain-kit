"""Init retries repository slugs until the configuration loader accepts them."""
import json
import contextlib
import importlib
import io
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "chain"))
config = importlib.import_module("config")
cli = importlib.import_module("pr_chain_kit.cli")


def check_init(dry_run):
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Path(tmp) / "pr-chain" / "config" / "settings.json"
        answers = iter(["", "owner/bad repo", "owner/", "/repo", "a/b/c", "café/repo", "owner/name",
                        "org.valid/repo-name_1", tmp, "alice", "bot", "ci/tests"])
        prompts = []

        def answer(label, default=""):
            prompts.append(label)
            assert not cfg.exists(), "config was written before all answers were collected"
            return next(answers)

        output = io.StringIO()
        with (patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}), patch.object(cli, "ask", side_effect=answer),
              patch.object(cli.shutil, "which", return_value="/bin/true"),
              patch.object(cli.subprocess, "run", return_value=type("Result", (), {"returncode": 0})()),
              contextlib.redirect_stdout(output)):
            cli.init(["--dry-run"] if dry_run else [])
        assert prompts.count("GitHub repo (owner/name)") == 8, prompts
        assert "owner/name" in output.getvalue(), output.getvalue()
        if dry_run:
            assert not cfg.exists()
        else:
            settings = json.loads(cfg.read_text())
            assert settings["repo"]["slug"] == "org.valid/repo-name_1"
            os.environ["PR_CHAIN_CONFIG"] = str(cfg.with_name("config.json"))
            assert config.configure_standalone().configured


check_init(False)
check_init(True)
print("issue 195 init slug validation: ok")
