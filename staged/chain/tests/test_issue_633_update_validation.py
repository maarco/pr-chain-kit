"""Managed release validation must require the stage failure module (#633)."""
import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

updates = importlib.import_module("pr_chain_kit.updates")

assert "stage_failures.py" in updates.CONTROL_MODULES, "release validation must require the stage breaker module"
