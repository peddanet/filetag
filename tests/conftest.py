"""Test configuration: progress output and skipping of unchanged bundle tests.

Both plugins come from the dev-conventions bundle and live in ``tools/``.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
pytest_plugins = ["pytest_progress", "bundle_tests"]
