"""Listening windows: loudness, pauses and the transcript of chosen stretches of a recording.

Port of the prototype ``aicd_listen`` v2 (2026-11-23), whose transcripts of
four windows of room 3 decided every boundary of that afternoon. The output
is the prototype's line by line, so a transcript of filetag can be compared
with ``diff`` against one of the prototype:

* a header ``=== window H:MM:SS - H:MM:SS (N.N min) ===``;
* one line per pause (``pause silence|quiet N s until H:MM:SS``) and per
  transcript segment (``[mean dB] text``), sorted by position.

Two weaknesses of the prototype are kept on purpose (owner, 2026-11-30): a
quiet stretch that contains a silence is listed beside it, and text the
speech model invents in silence stays (its mean level shows it, for example
``-70 dB``). Correcting them is a proposal of its own.

The module is pure and uses the standard library only (the controller
imports it): loudness values, segments and positions come from outside;
the loudness of the samples is measured in :mod:`filetag.worker.listen`.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from filetag.split.timetable import hms, parse_hms

STEP = 0.5


@dataclass(frozen=True)
class Window:
    """One stretch of the recording to listen to.

    Attributes:
        start: First second in the whole recording.
        end: Last second in the whole recording.
    """

    start: float
    end: float

    @property
    def minutes(self) -> float:
        """Length in minutes.

        Returns:
            The length.
        """
        return (self.end - self.start) / 60

    @property
    def label(self) -> str:
        """Both ends as ``H:MM:SS-H:MM:SS``.

        Returns:
            The label.
        """
        return f"{hms(self.start)}-{hms(self.end)}"

    def file_name(self, model: str) -> str:
        """Name of the transcript file of this window.

        Args:
            model: Speech model; transcripts of different models never mix.

        Returns:
            ``listen-H_MM_SS-H_MM_SS-<model>.txt``.
        """
        safe_model = "".join(c if c.isalnum() or c in "-." else "_" for c in model)
        return f"listen-{self.label.replace(':', '_')}-{safe_model}.txt"


@dataclass(frozen=True)
class Spoken:
    """One transcript segment, positions relative to the window start.

    Attributes:
        start: First second.
        end: Last second.
        text: What was said.
    """

    start: float
    end: float
    text: str


def parse_window(text: str) -> Window:
    """Read ``START-END`` (``H:MM:SS-H:MM:SS``).

    Args:
        text: The window.

    Returns:
        The window.

    Raises:
        ValueError: Malformed, or the end is not after the start.
    """
    parts = text.split("-")
    if len(parts) != 2:
        raise ValueError(f"not a window START-END: {text!r}")
    start, end = parse_hms(parts[0]), parse_hms(parts[1])
    if end <= start:
        raise ValueError(f"the window {text!r} ends before it starts")
    return Window(start, end)


def pauses(values: list[float], start: float, minimum: float,
           step: float = STEP) -> list[tuple[float, float, str]]:
    """Find silent or quiet stretches: 20 dB (silence) or 9 dB (quiet) below speech.

    Speech is the 90th percentile of the window. A quiet stretch is dropped
    only when it lies inside a silence; as the quiet one is never shorter,
    both usually stay (prototype behaviour, kept on purpose).

    Args:
        values: Loudness per step.
        start: Position of the first value in the whole recording.
        minimum: Shortest stretch in seconds.
        step: Seconds per value.

    Returns:
        ``(start, end, kind)`` sorted by position.
    """
    if not values:
        return []
    loud = sorted(values)[int(len(values) * 0.9)]
    found: list[tuple[float, float, str]] = []
    for gap, kind in ((20.0, "silence"), (9.0, "quiet")):
        begin: int | None = None
        for k, value in enumerate(values + [0.0]):
            if value < loud - gap and k < len(values):
                begin = k if begin is None else begin
            elif begin is not None:
                if (k - begin) * step >= minimum:
                    a, b = start + begin * step, start + k * step
                    if kind == "silence" or not any(x[0] <= a and b <= x[1] for x in found):
                        found.append((a, b, kind))
                begin = None
    return sorted(found)


def mean_db(values: list[float], start: float, a: float, b: float, step: float = STEP) -> float:
    """Mean loudness between two absolute positions.

    Args:
        values: Loudness per step.
        start: Position of the first value.
        a: First second.
        b: Last second.
        step: Seconds per value.

    Returns:
        The mean, or -99.0 when the stretch holds no value.
    """
    part = values[max(0, int((a - start) / step)):max(1, int((b - start) / step))]
    return sum(part) / len(part) if part else -99.0


def window_lines(window: Window, values: list[float], spoken: Iterable[Spoken], minimum: float) -> list[str]:
    """Build the lines of one window, as the prototype prints them.

    Args:
        window: The window.
        values: Loudness per step of the window.
        spoken: Transcript segments, relative to the window start.
        minimum: Shortest pause in seconds that is listed.

    Returns:
        Header, then pauses and transcript lines in time order.
    """
    events = [(x, "P", f"pause {kind} {y - x:.0f} s until {hms(y)}")
              for x, y, kind in pauses(values, window.start, minimum)]
    for segment in spoken:
        s0, s1 = window.start + segment.start, window.start + segment.end
        events.append((s0, "T", f"[{mean_db(values, window.start, s0, s1):5.1f} dB] {segment.text.strip()}"))
    lines = [f"=== window {hms(window.start)} - {hms(window.end)} ({window.minutes:.1f} min) ==="]
    lines += [f"{hms(position)}  {text}" for position, _, text in sorted(events)]
    return lines


def counts(lines: list[str]) -> tuple[int, int]:
    """Count transcript and pause lines of one window.

    Args:
        lines: Lines of :func:`window_lines`.

    Returns:
        Number of transcript lines and of pause lines.
    """
    said = sum(1 for line in lines if "  [" in line)
    quiet = sum(1 for line in lines if "  pause " in line)
    return said, quiet
