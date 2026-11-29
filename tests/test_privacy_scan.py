"""Tests of the privacy gate tools/privacy_scan.py."""
import subprocess
from pathlib import Path

import pytest
from privacy_scan import PrivacyScan

ROOT = Path(__file__).resolve().parent.parent
GIT_TIMEOUT = 60


def git(repo: Path, *args: str, email: str = "1+dev@users.noreply.github.com") -> None:
    """Run git in a test repository with a fixed identity.

    Args:
        repo: Repository folder.
        *args: git arguments.
        email: Address used as author and committer.
    """
    env = {"GIT_AUTHOR_NAME": "dev", "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": "dev",
           "GIT_COMMITTER_EMAIL": email, "PATH": "/usr/bin:/bin", "HOME": str(repo)}
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env,
                   timeout=GIT_TIMEOUT)


@pytest.fixture(name="repo")
def fixture_repo(tmp_path: Path) -> Path:
    """A repository with one clean commit.

    Args:
        tmp_path: Temporary folder of pytest.

    Returns:
        The repository folder.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("nothing to see\n", encoding="utf-8")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-q", "-m", "first")
    return repo


def test_clean_repository_passes(repo: Path) -> None:
    """No listed term and only no-reply identities: exit 0.

    Args:
        repo: Test repository.
    """
    assert PrivacyScan(str(repo), ["loremhost"]).run() == 0


def test_term_in_file_path_and_message_is_found(repo: Path) -> None:
    """A term counts in contents, paths and commit messages; allowed phrases are blanked.

    Args:
        repo: Test repository.
    """
    (repo / "loremhost.txt").write_text("see loremhost and sea level\n", encoding="utf-8")
    git(repo, "add", "loremhost.txt")
    git(repo, "commit", "-q", "-m", "add loremhost notes")
    scan = PrivacyScan(str(repo), ["loremhost", "level"], ["sea level"])
    assert scan.run() == 1
    places = {location.split(":")[0] for location, _ in scan.findings}
    assert {"path loremhost.txt", "loremhost.txt", "commit messages"} <= places
    assert all(term.lower() != "level" for _, term in scan.findings)


def test_real_address_fails_unless_allowed(repo: Path) -> None:
    """A committer address that is no no-reply address is a finding unless allowed alone.

    Args:
        repo: Test repository.
    """
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    git(repo, "add", "b.txt")
    git(repo, "commit", "-q", "-m", "second", email="user@example.invalid")
    assert PrivacyScan(str(repo), ["loremhost"]).run() == 1
    assert PrivacyScan(str(repo), ["loremhost"], ["user@example.invalid"]).run() == 0


def test_without_terms_fails_outside_ci(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A gate must not pass because its input is missing; CI skips it.

    Args:
        repo: Test repository.
        monkeypatch: pytest fixture.
    """
    monkeypatch.delenv("CI", raising=False)
    assert PrivacyScan(str(repo), []).run() == 2
    monkeypatch.setenv("CI", "true")
    assert PrivacyScan(str(repo), []).run() == 0


def test_lists_follow_xdg_config_home(tmp_path: Path) -> None:
    """The lists live below XDG_CONFIG_HOME; a relative value falls back to ~/.config.

    Args:
        tmp_path: Temporary folder of pytest.
    """
    assert PrivacyScan.list_dir({"XDG_CONFIG_HOME": str(tmp_path)}) == tmp_path / "filetag" / "privacy"
    assert PrivacyScan.list_dir({"XDG_CONFIG_HOME": "rel"}) == Path.home() / ".config" / "filetag" / "privacy"
    assert PrivacyScan.old_list_dir({"FILETAG_HOME": str(tmp_path)}) == tmp_path / "privacy"


def test_old_lists_are_moved_once_never_overwritten(tmp_path: Path) -> None:
    """Old-layout lists move to the new folder; an existing file there is kept.

    Args:
        tmp_path: Temporary folder of pytest.
    """
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    (old / "denylist.txt").write_text("loremhost\n", encoding="utf-8")
    (old / "allowlist.txt").write_text("old phrase\n", encoding="utf-8")
    new.mkdir()
    (new / "allowlist.txt").write_text("new phrase\n", encoding="utf-8")
    report = PrivacyScan.move_old_lists(old, new)
    assert (new / "denylist.txt").read_text(encoding="utf-8") == "loremhost\n"
    assert (new / "allowlist.txt").read_text(encoding="utf-8") == "new phrase\n"
    assert (old / "allowlist.txt").exists()
    assert any(line.startswith("moved") for line in report) and any(line.startswith("kept") for line in report)
    (old / "allowlist.txt").unlink()
    assert PrivacyScan.move_old_lists(old, new) == [f"removed empty folder {old}"]


def test_samples_parse_and_hold_terms() -> None:
    """The samples in examples/privacy are readable lists with entries."""
    deny = PrivacyScan.read_list(ROOT / "examples" / "privacy" / "denylist.sample.txt")
    allow = PrivacyScan.read_list(ROOT / "examples" / "privacy" / "allowlist.sample.txt")
    assert deny and allow
    assert "user@example.invalid" in PrivacyScan(str(ROOT), deny, allow).allowed_addresses
