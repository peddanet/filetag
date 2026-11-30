"""Test configuration: progress output, skipping of unchanged bundle tests, isolation.

The two plugins come from the dev-conventions bundle and live in ``tools/``.
Every test runs with its own home directory and XDG folders, so no test can
read or move files of the real installation (database, prompts, privacy lists),
and without colour codes (``NO_COLOR``), whatever the CI sets.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
pytest_plugins = ["pytest_progress", "bundle_tests"]


@pytest.fixture(autouse=True)
def isolated_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point HOME and every XDG base directory into a temporary folder.

    Args:
        tmp_path_factory: pytest fixture for temporary folders.
        monkeypatch: pytest fixture.

    Returns:
        The temporary home directory.
    """
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    for name, sub in (("XDG_CONFIG_HOME", ".config"), ("XDG_STATE_HOME", ".local/state"),
                      ("XDG_DATA_HOME", ".local/share"), ("XDG_CACHE_HOME", ".cache")):
        monkeypatch.setenv(name, str(home / sub))
    monkeypatch.delenv("FILETAG_HOME", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)  # CI sets it; tests compare plain text
    monkeypatch.setenv("NO_COLOR", "1")
    return home
