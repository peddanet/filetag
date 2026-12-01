"""Folders of an installation (XDG layout) and the one-time move from the old layout."""
from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
from pathlib import Path

ENV = "FILETAG_HOME"
TOOL = "filetag"
OLD_ROOT = Path("~/.local/share/filetag")
DATABASE = "filetag.db"
DATABASE_FILES = (DATABASE, DATABASE + "-wal", DATABASE + "-shm")


def _xdg(env: Mapping[str, str], name: str, default: str) -> Path:
    """Resolve one XDG base directory.

    Args:
        env: Environment.
        name: Variable name, e.g. ``XDG_STATE_HOME``.
        default: Default below the home directory, e.g. ``.local/state``.

    Returns:
        The variable when it is an absolute path, else ``~/<default>``.
    """
    value = env.get(name, "")
    return Path(value) if value and os.path.isabs(value) else Path.home() / default


class Home:
    """Locates the folders of filetag.

    By default the XDG layout: the database and logs below
    ``$XDG_STATE_HOME/filetag`` (``~/.local/state/filetag``), settings and the
    private prompts below ``$XDG_CONFIG_HOME/filetag`` (``~/.config/filetag``),
    re-creatable downloads such as speech models below ``$XDG_CACHE_HOME/filetag``
    (``~/.cache/filetag``).
    ``$FILETAG_HOME`` puts everything into that one folder instead (tests,
    portable setups).

    Attributes:
        root: Folder of the database (state folder).
        config: Folder of settings and prompts.
        cache: Folder of re-creatable downloads (speech models).
        single: True when ``$FILETAG_HOME`` is set.
    """

    def __init__(self, environ: Mapping[str, str] | None = None):
        """Resolve the folders.

        Args:
            environ: Environment to read ``FILETAG_HOME`` and ``XDG_*_HOME``
                from; default ``os.environ``.
        """
        env = os.environ if environ is None else environ
        given = env.get(ENV)
        self.single = bool(given)
        if given:
            self.root = Path(given).expanduser()
            self.config = self.root
            self.cache = self.root / "cache"
        else:
            self.root = _xdg(env, "XDG_STATE_HOME", ".local/state") / TOOL
            self.config = _xdg(env, "XDG_CONFIG_HOME", ".config") / TOOL
            self.cache = _xdg(env, "XDG_CACHE_HOME", ".cache") / TOOL

    @property
    def database(self) -> Path:
        """Path of the database file.

        Returns:
            ``<state folder>/filetag.db``.
        """
        return self.root / DATABASE

    @property
    def settings(self) -> Path:
        """Path of the settings file.

        Returns:
            ``<config folder>/filetag.ini``.
        """
        return self.config / "filetag.ini"

    @property
    def prompts(self) -> Path:
        """Folder of the private prompt files.

        Returns:
            ``<config folder>/prompts``.
        """
        return self.config / "prompts"

    def ensure(self) -> Path:
        """Create the state folder with mode 0700 if it does not exist.

        Returns:
            The state folder.
        """
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        return self.root

    def migrate(self, old_root: Path | None = None) -> list[str]:
        """Move files of the old layout (``~/.local/share/filetag``) once.

        The database (with its ``-wal`` and ``-shm`` files) goes to the state
        folder, the prompt folder to the config folder. Nothing is
        overwritten: a file whose target exists stays where it is and is
        reported. The old folder itself stays, because the installed venv
        lives there. With ``$FILETAG_HOME`` nothing is moved.

        Args:
            old_root: Folder of the old layout; default ``~/.local/share/filetag``.

        Returns:
            One line per move and per file left in place.
        """
        if self.single:
            return []
        old = (old_root or OLD_ROOT).expanduser()
        report: list[str] = []
        moves = [(old / name, self.root / name) for name in DATABASE_FILES]
        moves.append((old / "prompts", self.prompts))
        for source, target in moves:
            if not source.exists():
                continue
            if target.exists():
                report.append(f"kept {source}: {target} exists already")
                continue
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            report.append(f"moved {source} -> {target}")
        return report
