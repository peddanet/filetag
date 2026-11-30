"""Timetable of an event and the mapping between clock time and stream position."""
from __future__ import annotations

import csv
import io
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# stop words of prototype v12 (verified on 31 talks); title words in this set never count
STOP = {"und", "der", "die", "das", "von", "zum", "mit", "fur", "the", "and", "for",
        "with", "ein", "eine", "wie", "was", "ohne", "ins", "auf", "den", "dem", "des",
        "gmbh", "eg", "ag", "ich", "mein", "kann", "jetzt", "selbst", "next", "era"}


def tokens(text: str) -> list[str]:
    """Split a text into lower-case ASCII words.

    Args:
        text: Any text.

    Returns:
        The words; accents are dropped (``Jörg`` -> ``jorg``).
    """
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return [word for word in re.split(r"[^a-z0-9]+", plain.lower()) if word]


def hms(seconds: float) -> str:
    """Format seconds as ``H:MM:SS``.

    Args:
        seconds: Position or length; negative values count as 0.

    Returns:
        The formatted time.
    """
    return str(timedelta(seconds=round(max(0.0, seconds))))


def parse_hms(text: str) -> float:
    """Read ``H:MM:SS`` (or ``MM:SS``) as seconds.

    Args:
        text: The time.

    Returns:
        Seconds.

    Raises:
        ValueError: If the text is no such time.
    """
    parts = text.strip().split(":")
    if not 2 <= len(parts) <= 3 or not all(part.isdigit() for part in parts):
        raise ValueError(f"not a time H:MM:SS: {text!r}")
    value = 0
    for part in parts:
        value = value * 60 + int(part)
    return float(value)


@dataclass
class Slot:
    """One line of the timetable.

    Attributes:
        start: Scheduled start, local ``HH:MM``.
        end: Scheduled end, local ``HH:MM``.
        speaker: Speakers, organisations in brackets.
        title: Title of the talk or the break.
        kind: ``talk`` or ``break``.
    """

    start: str
    end: str
    speaker: str
    title: str
    kind: str = "talk"

    def names(self) -> list[str]:
        """Words of the speaker names, organisations in brackets dropped.

        Returns:
            Words of at least three letters.
        """
        plain = re.sub(r"\([^)]*\)", " ", self.speaker)
        return [word for word in tokens(plain) if len(word) >= 3]

    def title_words(self) -> list[str]:
        """Significant words of the title.

        Returns:
            Words of at least four letters that are not stop words.
        """
        return [word for word in tokens(self.title) if len(word) >= 4 and word not in STOP]


def parse_timetable(text: str) -> list[Slot]:
    """Read a timetable CSV ``start;end;speaker;title;kind`` (``kind`` optional).

    Args:
        text: Content of the file.

    Returns:
        The slots in file order.

    Raises:
        ValueError: If a required column is missing or a time is malformed.
    """
    rows = csv.DictReader(io.StringIO(text), delimiter=";")
    missing = {"start", "end", "speaker", "title"} - set(rows.fieldnames or [])
    if missing:
        raise ValueError(f"timetable lacks the columns {', '.join(sorted(missing))}")
    slots = []
    for row in rows:
        for key in ("start", "end"):
            if not re.fullmatch(r"\d{1,2}:\d{2}", row[key].strip()):
                raise ValueError(f"timetable: {key} {row[key]!r} is no HH:MM")
        kind = (row.get("kind") or "talk").strip() or "talk"
        if kind not in ("talk", "break"):
            raise ValueError(f"timetable: kind {kind!r} is neither talk nor break")
        slots.append(Slot(row["start"].strip(), row["end"].strip(), row["speaker"].strip(),
                          row["title"].strip(), kind))
    return slots


def read_timetable(path: Path) -> list[Slot]:
    """Read a timetable file.

    Args:
        path: CSV file (UTF-8).

    Returns:
        The slots in file order.
    """
    return parse_timetable(Path(path).read_text(encoding="utf-8"))


class StreamClock:
    """Converts between the local clock of the event and positions in the recording.

    Attributes:
        start: Actual start of the stream (UTC), e.g. ``release_timestamp`` of yt-dlp.
        day: Date of the event, ``YYYY-MM-DD``.
        zone: Time zone of the timetable.
    """

    def __init__(self, start: datetime, day: str, zone: str = "Europe/Berlin") -> None:
        """Fix the reference points.

        Args:
            start: Stream start; a naive value is taken as UTC.
            day: Date of the timetable.
            zone: IANA time zone of the timetable.
        """
        self.start = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
        self.day = day
        self.zone = ZoneInfo(zone)

    def position(self, hhmm: str) -> float:
        """Position in the recording of a clock time of the timetable.

        Args:
            hhmm: Local time ``HH:MM`` on the day of the event.

        Returns:
            Seconds after the stream start (negative before it).
        """
        local = datetime.strptime(f"{self.day} {hhmm}", "%Y-%m-%d %H:%M").replace(tzinfo=self.zone)
        return (local - self.start).total_seconds()

    def clock_of(self, position: float) -> str:
        """Local clock time of a position, for file names.

        Args:
            position: Seconds after the stream start.

        Returns:
            ``HHMM``.
        """
        return f"{(self.start + timedelta(seconds=position)).astimezone(self.zone):%H%M}"
