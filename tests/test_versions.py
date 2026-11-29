"""filetag is one distribution with one version."""
import pathlib
import re

import filetag
from filetag import core, protocol, providers, worker

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_version_is_semver_and_shared_by_all_parts():
    """One release tag covers every part, so each part reports the root version."""
    assert re.fullmatch(r"\d+\.\d+\.\d+", filetag.__version__)
    assert {core.__version__, protocol.__version__, providers.__version__,
            worker.__version__} == {filetag.__version__}


def test_changelog_has_unreleased_or_current_version():
    """The change log names the current version or collects under Unreleased."""
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [Unreleased]" in text or f"## [{filetag.__version__}]" in text
