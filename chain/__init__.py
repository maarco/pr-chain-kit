"""The chain's modules import each other by plain name; this lets `from chain import ...` work the same way."""
import importlib
import sys
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parent))

# Package and plain-name imports must share the same live settings object.
if "config" in sys.modules:
    sys.modules.setdefault(f"{__name__}.config", sys.modules["config"])
else:
    sys.modules["config"] = importlib.import_module(f"{__name__}.config")
