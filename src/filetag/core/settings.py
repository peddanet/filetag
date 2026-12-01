"""Settings file ``~/.config/filetag/filetag.ini``.

Order of precedence: an option on the command line, then the settings file,
then the built-in default. The template with every key and its comment is a
real file of the package (``filetag/data/filetag.ini``); ``filetag config
init`` copies it, ``filetag config set`` changes one line and keeps the
comments.
"""
from __future__ import annotations

import configparser
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

FILE_NAME = "filetag.ini"


@dataclass(frozen=True)
class Key:
    """One setting.

    Attributes:
        section: Section in the file.
        name: Key in the section.
        default: Built-in default as text.
        parse: Converts and checks the text; raises ValueError.
        help: Short description.
    """

    section: str
    name: str
    default: str
    parse: Callable[[str], object]
    help: str

    @property
    def dotted(self) -> str:
        """Name used on the command line.

        Returns:
            ``<section>.<name>``.
        """
        return f"{self.section}.{self.name}"


def _text(value: str) -> str:
    """Accept a non-empty text.

    Args:
        value: Raw value.

    Returns:
        The value.

    Raises:
        ValueError: The value is empty or starts with ``-``.
    """
    if not value or value.startswith("-"):
        raise ValueError("must not be empty or start with '-'")
    return value


def _seconds(value: str) -> float:
    """Accept a positive number of seconds.

    Args:
        value: Raw value.

    Returns:
        The number.

    Raises:
        ValueError: Not a number above 0.
    """
    number = float(value)
    if number <= 0:
        raise ValueError("must be above 0")
    return number


def _count(value: str) -> int:
    """Accept a whole number of 0 or more.

    Args:
        value: Raw value.

    Returns:
        The number.

    Raises:
        ValueError: Not a whole number of 0 or more.
    """
    number = int(value)
    if number < 0:
        raise ValueError("must be 0 or more")
    return number


def _optional(value: str) -> str:
    """Accept an empty value (meaning "same as ...") or a safe text.

    Args:
        value: Raw value.

    Returns:
        The value.

    Raises:
        ValueError: The value starts with ``-``.
    """
    return value if not value else _text(value)


def _zone(value: str) -> str:
    """Accept an IANA time zone.

    Args:
        value: Raw value, e.g. ``Europe/Berlin``.

    Returns:
        The value.

    Raises:
        ValueError: Unknown time zone.
    """
    try:
        ZoneInfo(_text(value))
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("unknown time zone") from exc
    return value


STORE_CHOICES = ("ask", "worker", "local", "both")


def _store(value: str) -> str:
    """Accept where cut pieces are kept.

    Args:
        value: Raw value.

    Returns:
        The value.

    Raises:
        ValueError: Not one of :data:`STORE_CHOICES`.
    """
    if value not in STORE_CHOICES:
        raise ValueError(f"must be one of {', '.join(STORE_CHOICES)}")
    return value


KEYS = (
    Key("analyze", "host", "local", _text, "SSH destination of the worker; local = this machine"),
    Key("analyze", "model", "qwen3-vl:8b-instruct", _text, "Ollama model for the frames"),
    Key("analyze", "interval", "5", _seconds, "seconds between two frames"),
    Key("analyze", "think_every", "6", _count, "every N-th frame with thinking; 0 never, 1 always"),
    Key("analyze", "max_frames", "0", _count, "upper limit of frames per file; 0 = no limit"),
    Key("split", "host", "", _optional, "host of the recordings; empty = analyze.host"),
    Key("split", "model", "", _optional, "vision model for the cards; empty = analyze.model"),
    Key("split", "tz", "Europe/Berlin", _zone, "time zone of the timetables"),
    Key("split", "store", "ask", _store, "where cut pieces stay: ask, worker, local, both"),
    Key("split", "local_dir", "~/Videos/filetag-split", _text, "folder on this machine for local copies"),
    Key("listen", "model", "small", _text, "faster-whisper model of filetag listen"),
    Key("listen", "language", "de", _text, "language of the speech in the recordings"),
    Key("listen", "pause", "5", _seconds, "shortest pause in seconds that a transcript lists"),
)
BY_NAME = {key.dotted: key for key in KEYS}


def template() -> str:
    """Text of the shipped settings template.

    Returns:
        Content of ``filetag/data/filetag.ini``.
    """
    return resources.files("filetag").joinpath("data", FILE_NAME).read_text(encoding="utf-8")


class Settings:
    """Values of the settings file with their source.

    Attributes:
        path: The settings file.
        values: Parsed value per dotted key.
        source: ``file`` or ``default`` per dotted key.
    """

    def __init__(self, path: Path):
        """Read the file if it exists.

        Args:
            path: The settings file.

        Raises:
            ValueError: Unknown section or key, or a value that does not fit.
        """
        self.path = path
        self.values: dict[str, object] = {}
        self.source: dict[str, str] = {}
        parser = configparser.ConfigParser(interpolation=None)
        if path.is_file():
            try:
                parser.read(path, encoding="utf-8")
            except configparser.Error as exc:
                raise ValueError(f"{path}: {exc}") from exc
        for section in parser.sections():
            for name in parser[section]:
                if f"{section}.{name}" not in BY_NAME:
                    raise ValueError(f"{path}: unknown setting {section}.{name} "
                                     f"(known: {', '.join(BY_NAME)})")
        for key in KEYS:
            raw = parser.get(key.section, key.name, fallback=None)
            self.source[key.dotted] = "default" if raw is None else "file"
            self.values[key.dotted] = self._parse(key, key.default if raw is None else raw.strip())

    def _parse(self, key: Key, raw: str) -> object:
        """Convert one value.

        Args:
            key: The setting.
            raw: Its text.

        Returns:
            The converted value.

        Raises:
            ValueError: The value does not fit, with file and key.
        """
        try:
            return key.parse(raw)
        except ValueError as exc:
            raise ValueError(f"{self.path}: {key.dotted} = {raw!r}: {exc}") from exc

    def get(self, dotted: str) -> object:
        """Value of one setting.

        Args:
            dotted: ``<section>.<name>``.

        Returns:
            The value from the file or the default.
        """
        return self.values[dotted]

    def init(self) -> bool:
        """Write the template unless the file exists.

        Returns:
            True when the file was written, False when it existed already.
        """
        if self.path.exists():
            return False
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(template())
        return True

    def set(self, dotted: str, raw: str) -> str:
        """Change one value in the file and keep every comment.

        A missing file is created from the template first. The line
        ``<name> = ...`` in the section is replaced; a missing key is added
        at the end of its section, a missing section at the end of the file.

        Args:
            dotted: ``<section>.<name>``.
            raw: New value as text.

        Returns:
            The old value as text (the default when the file had none).

        Raises:
            ValueError: Unknown key or a value that does not fit.
        """
        key = BY_NAME.get(dotted)
        if key is None:
            raise ValueError(f"unknown setting {dotted} (known: {', '.join(BY_NAME)})")
        self._parse(key, raw)
        self.init()
        lines = self.path.read_text(encoding="utf-8").splitlines()
        section, end, line_of_key = "", None, None
        for number, line in enumerate(lines):
            head = re.fullmatch(r"\s*\[([^]]+)\]\s*", line)
            if head:
                if section == key.section and end is None:
                    end = number
                section = head.group(1).strip()
            elif section == key.section and re.match(rf"\s*{key.name}\s*[=:]", line):
                line_of_key = number
        new = f"{key.name} = {raw}"
        if line_of_key is not None:
            lines[line_of_key] = new
        elif section == key.section or end is not None:
            lines.insert(len(lines) if end is None else end, new)
        else:
            lines += ["", f"[{key.section}]", new]
        old = str(self.values[dotted]) if self.source[dotted] == "file" else key.default
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.chmod(self.path, 0o600)
        self.values[dotted], self.source[dotted] = key.parse(raw), "file"
        return old
