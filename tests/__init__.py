"""Tests run from a plain checkout: put src/ on the import path so nothing needs installing."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
