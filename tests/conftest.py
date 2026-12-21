"""Pytest bootstrap: make project-root imports (utils, app) resolvable."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
