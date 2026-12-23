"""The chain's modules import each other by plain name; this lets `from chain import ...` work the same way."""
import sys
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parent))
