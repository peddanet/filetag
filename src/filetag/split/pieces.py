"""Talks with their boundaries and the files that cover the whole stream.

Rules (handover "Conference recording segmentation" v2 with the owner's
corrections of 2026-11-28):

* every second of the stream belongs to exactly one piece (G2);
* a talk file is ``<stem>_1-Vortrag``; speech before it is ``_0-<Label>``
  when there is one part, ``_0a-``, ``_0b-`` ... when there are several
  (correction 2: letters only with two or more parts);
* a silent pre-programme belongs to the pause (G5);
* W-4 (replaces the 20-s drop of v12, correction 1): a remainder shorter
  than ``min_piece`` seconds is not dropped but attached to the previous
  piece - or, at the very start of the stream, to the next one. Talk pieces
  are never merged away.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

from filetag.split.timetable import Slot, hms

MIN_PIECE = 20.0


@dataclass
class Talk:  # pylint: disable=too-many-instance-attributes
    """One talk of the timetable with its boundaries (positions in seconds).

    Attributes:
        slot: Timetable line.
        expected: Position of the scheduled start.
        talk: Start of the talk (the moderator's introduction, G3).
        clip: Start of everything before the talk (pre-programme, pre-interview).
        end: End of the talk including questions and thanks.
        delay: ``talk - expected`` of the picture search.
        break_after: True if a break of the timetable follows.
        note: Reason why the boundaries need a look (empty when fine).
        parts: Labelled parts before the talk: ``(position, label)``.
        clip_fixed: True if ``clip`` was set by hand.
        pre_silent: True if the stretch ``clip..talk`` is silent (belongs to the pause).
        anchor: Position of the frame that names the talk, -1 when none was found.
        kind: Frame class at the anchor (``announcement``, ``slide``, ``stage``, ``other``, ``-``).
        score: Match of the anchor frame text against the timetable line (0..1).
        evidence: Timetable words found in the anchor frame.
        card_first: First second of the announcement card, -1 without card.
        card_last: Last second of the announcement card, -1 without card.
        start_source: Where the talk start comes from: ``picture``, ``schedule``, ``sound``, ``hand``.
        end_source: Where the talk end comes from (same values).
        clip_source: Where the clip start comes from (same values).
    """

    slot: Slot
    expected: float = 0.0
    talk: float = 0.0
    clip: float = 0.0
    end: float = 0.0
    delay: float = 0.0
    break_after: bool = False
    note: str = ""
    parts: list[tuple[float, str]] = field(default_factory=list)
    clip_fixed: bool = False
    pre_silent: bool = False
    anchor: float = -1.0
    kind: str = "-"
    score: float = 0.0
    evidence: str = ""
    card_first: float = -1.0
    card_last: float = -1.0
    start_source: str = "schedule"
    end_source: str = "schedule"
    clip_source: str = "schedule"

    @property
    def status(self) -> str:
        """Tell whether the talk needs a look.

        Returns:
            ``CHECK`` when a note exists, else ``ok``.
        """
        return "CHECK" if self.note else "ok"


@dataclass
class Piece:
    """One output file.

    Attributes:
        start: First second in the recording.
        end: End in the recording.
        name: File name.
        title: Title metadata.
        artist: Artist metadata (speakers).
        kind: ``filler``, ``part`` or ``talk``.
        slot: Scheduled start (``HH:MM``) of the talk the piece belongs to; empty for fillers.
    """

    start: float
    end: float
    name: str
    title: str
    artist: str
    kind: str
    slot: str = ""


def safe(text: str, limit: int = 60) -> str:
    """Turn a text into a file-name part: ASCII, ``_`` instead of separators.

    Args:
        text: Any text; organisations in brackets are dropped.
        limit: Maximal length.

    Returns:
        The name part.
    """
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    plain = re.sub(r"\([^)]*\)", "", plain)
    return re.sub(r"[^A-Za-z0-9]+", "_", plain).strip("_")[:limit]


def talk_stem(prefix: str, slot: Slot) -> str:
    """Build the common start of the file names of a talk (G1).

    Args:
        prefix: Event prefix, e.g. ``AICD2026``.
        slot: Timetable line.

    Returns:
        ``<prefix>_<HHMM>_<speaker>_<title>`` without extension.
    """
    return f"{prefix}_{slot.start.replace(':', '')}_{safe(slot.speaker, 40)}_{safe(slot.title)}"


def _absorb_short(raw: list[Piece], min_piece: float) -> list[Piece]:
    """Attach remainders shorter than ``min_piece`` to a neighbour (W-4).

    Args:
        raw: Contiguous pieces in stream order.
        min_piece: Shortest piece that stays a file of its own.

    Returns:
        Contiguous pieces without short fillers or parts.
    """
    out: list[Piece] = []
    carry: float | None = None          # start of short pieces before the first kept one
    for piece in raw:
        if piece.end - piece.start >= min_piece or piece.kind == "talk":
            if carry is not None:
                piece.start, carry = carry, None
            out.append(piece)
        elif out:
            out[-1].end = piece.end
        elif carry is None:
            carry = piece.start
    if carry is not None:               # nothing long enough at all: one piece
        first = raw[0]
        first.end = raw[-1].end
        out.append(first)
    return out


def _label_parts(pieces: list[Piece]) -> list[Piece]:
    """Name the pre-talk parts of each talk: ``_0-`` alone, ``_0a-``/``_0b-`` for several.

    Args:
        pieces: Pieces whose part names still hold the placeholder ``{tag}``.

    Returns:
        The same pieces with final names.
    """
    group: list[Piece] = []

    def flush() -> None:
        for index, piece in enumerate(group):
            tag = f"0{'abcdefghijklmnopqrstuvwxyz'[index]}" if len(group) > 1 else "0"
            piece.name = piece.name.replace("{tag}", tag)
        group.clear()

    for piece in pieces:
        if piece.kind == "part":
            group.append(piece)
        else:
            flush()
    flush()
    return pieces


def plan_pieces(talks: list[Talk], length: float, clock_of: Callable[[float], str],
                prefix: str, min_piece: float = MIN_PIECE) -> list[Piece]:
    """List all output files in stream order; together they cover the whole stream.

    Args:
        talks: Talks with final boundaries, in stream order.
        length: Length of the recording in seconds.
        clock_of: Local ``HHMM`` of a position (names of pauses).
        prefix: Event prefix of the file names.
        min_piece: Shortest filler or part that stays a file of its own.

    Returns:
        The pieces; they are contiguous from 0 to ``length``.
    """
    raw: list[Piece] = []
    cursor = 0.0

    def filler(start: float, end: float, kind: str) -> None:
        if end > start:
            raw.append(Piece(start, end, f"{prefix}_{clock_of(start)}_{kind}.mp4", kind, "",
                             "filler"))

    for index, talk in enumerate(talks):
        first = "Streambeginn" if index == 0 else "Pause"
        stem = talk_stem(prefix, talk.slot)
        if talk.pre_silent and not talk.parts:
            filler(cursor, talk.talk, first)          # silence belongs to the pause (G5)
        else:
            clip = max(cursor, min(talk.clip, talk.talk))
            filler(cursor, clip, first)
            bounds: list[tuple[float, str]] = [(clip, "Vorprogramm")]
            for pos, label in sorted(talk.parts):
                if not clip <= pos < talk.talk:
                    continue
                if pos - bounds[-1][0] < 1:
                    bounds[-1] = (bounds[-1][0], label)
                else:
                    bounds.append((pos, label))
            for k, (pos, label) in enumerate(bounds):
                stop = bounds[k + 1][0] if k + 1 < len(bounds) else talk.talk
                if stop > pos:
                    raw.append(Piece(pos, stop, f"{stem}_{{tag}}-{label}.mp4",
                                     f"{label}: {talk.slot.title}", talk.slot.speaker, "part",
                                     talk.slot.start))
        start = max(cursor, talk.talk)
        raw.append(Piece(start, max(start, talk.end), f"{stem}_1-Vortrag.mp4", talk.slot.title,
                         talk.slot.speaker, "talk", talk.slot.start))
        cursor = max(start, talk.end)
    filler(cursor, length, "Streamende")
    return _label_parts(_absorb_short(raw, min_piece))


def pieces_csv(pieces: list[Piece]) -> str:
    """Render the list of pieces as ``pieces.csv`` (same columns as the prototype).

    Args:
        pieces: Output files.

    Returns:
        CSV text with header ``video_start;video_end;minutes;file``.
    """
    lines = ["video_start;video_end;minutes;file"]
    lines += [f"{hms(p.start)};{hms(p.end)};{(p.end - p.start) / 60:.1f};{p.name}" for p in pieces]
    return "\n".join(lines) + "\n"
