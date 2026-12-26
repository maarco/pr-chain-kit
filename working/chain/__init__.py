"""The chain's modules import each other by plain name; this lets `from chain import ...` work the same way."""
import importlib
import sys
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parent))

# Package and plain-name imports must share this kit's live settings object.
config_module = sys.modules.get("config")
try:
    is_kit_config = Path(config_module.__file__).resolve() == Path(__file__).resolve().with_name("config.py")
except (AttributeError, OSError, TypeError):
    is_kit_config = False

if is_kit_config:
    sys.modules.setdefault(f"{__name__}.config", config_module)
else:
    config_module = importlib.import_module(f"{__name__}.config")
    sys.modules["config"] = config_module
