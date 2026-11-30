"""Boundaries set by hand (``fixes.csv``), the precursor of dragging them in the GUI.

One line per boundary; ``#`` starts a comment line; empty lines are ignored:

~~~text
HH:MM;start;H:MM:SS            talk start (file _1-Vortrag)
HH:MM;end;H:MM:SS              talk end
HH:MM;clip;H:MM:SS             start of everything before the talk; also the
                               end of the previous piece
HH:MM;part;H:MM:SS;Label       a labelled part before the talk starts here
~~~

``HH:MM`` is the scheduled start of the slot in the timetable.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from filetag.split.pieces import Talk
from filetag.split.timetable import parse_hms

KINDS = ("start", "end", "clip", "part")
LABEL = re.compile(r"[A-Za-z0-9_-]+")


@dataclass
class Fix:
    """One boundary set by hand.

    Attributes:
        slot: Scheduled start of the slot, ``HH:MM``.
        kind: ``start``, ``end``, ``clip`` or ``part``.
        position: Seconds in the recording.
        label: Label of a part (file name part).
    """

    slot: str
    kind: str
    position: float
    label: str = ""


def parse_fixes(text: str, log: Callable[[str], None] = lambda line: None) -> list[Fix]:
    """Read ``fixes.csv``.

    Args:
        text: Content of the file.
        log: Receives one line per ignored line.

    Returns:
        The valid boundaries in file order.
    """
    fixes = []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cells = [cell.strip() for cell in line.split(";")]
        try:
            if len(cells) < 3 or cells[1] not in KINDS:
                raise ValueError("unknown kind")
            label = cells[3] if len(cells) > 3 and cells[3] else "Vorprogramm"
            if cells[1] == "part" and not LABEL.fullmatch(label):
                raise ValueError("label may hold letters, digits, _ and - only")
            fixes.append(Fix(cells[0], cells[1], parse_hms(cells[2]),
                             label if cells[1] == "part" else ""))
        except ValueError as exc:
            log(f"fixes.csv: ignored line {line!r} ({exc})")
    return fixes


def apply_fixes(talks: list[Talk], fixes: list[Fix],
                log: Callable[[str], None] = lambda line: None) -> None:
    """Apply hand-set boundaries; then keep the pieces contiguous.

    A ``clip`` not set by hand follows the end of the previous talk unless a
    break lies between; parts outside ``clip .. start`` are dropped; a talk
    with parts never becomes part of a pause.

    Args:
        talks: Talks in stream order (changed in place).
        fixes: Boundaries from :func:`parse_fixes`.
        log: Receives one line per applied or ignored boundary.
    """
    by_slot = {talk.slot.start: talk for talk in talks}
    for fix in fixes:
        talk = by_slot.get(fix.slot)
        if talk is None:
            log(f"fixes.csv: ignored, no talk at {fix.slot}")
            continue
        if fix.kind == "start":
            talk.talk, talk.start_source = fix.position, "hand"
        elif fix.kind == "end":
            talk.end, talk.end_source = fix.position, "hand"
        elif fix.kind == "clip":
            talk.clip, talk.clip_fixed, talk.clip_source = fix.position, True, "hand"
        else:
            talk.parts.append((fix.position, fix.label))
        talk.note = "set by hand"
        log(f"{fix.slot} {fix.kind} set by hand" + (f" ({fix.label})" if fix.label else ""))
    for this, nxt in zip(talks, talks[1:]):
        if not this.break_after and not nxt.clip_fixed:
            nxt.clip, nxt.clip_source = this.end, this.end_source
    for talk in talks:
        if talk.talk < talk.clip:
            talk.clip, talk.clip_source = talk.talk, talk.start_source
        talk.parts = sorted(part for part in talk.parts if talk.clip <= part[0] < talk.talk)
        if talk.parts:
            talk.pre_silent = False
