"""Plan the split of one recording: picture, sound, hand-set boundaries, pieces.

The order of prototype v12: the picture search finds every talk start
(:mod:`filetag.split.picture`), the sound track moves starts and ends into
the pauses (:func:`filetag.split.sound.by_sound`), boundaries set by hand win
(:func:`filetag.split.fixes.apply_fixes`), silent pre-programmes join the
pause (:func:`filetag.split.sound.mark_silent_pre`), and the pieces cover the
whole recording (:func:`filetag.split.pieces.plan_pieces`).
"""
from __future__ import annotations

import csv
import io
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from filetag.split.fixes import Fix, apply_fixes
from filetag.split.picture import CardTracker, Frames, PictureSettings, Units, locate
from filetag.split.pieces import Piece, Talk, plan_pieces, talk_stem
from filetag.split.sound import SoundSettings, by_sound, mark_silent_pre
from filetag.split.timetable import Slot, StreamClock, hms


class Media(Protocol):
    """The part of :class:`filetag.worker.media.MediaTools` the plan needs."""

    def duration(self, video: Path) -> float:
        """Read the length in seconds.

        Args:
            video: Recording.
        """

    def thumb(self, video: Path, second: float) -> bytes:
        """Cut a small grey frame.

        Args:
            video: Recording.
            second: Position.
        """

    def levels(self, video: Path, start: float, end: float, step: float = 0.5) -> list[float]:
        """Measure loudness values in dBFS.

        Args:
            video: Recording.
            start: First second.
            end: Last second.
            step: Seconds per value.
        """


@dataclass
class SplitJob:
    """What to split and how.

    Attributes:
        video: Recording.
        slots: Timetable lines.
        clock: Clock of the stream.
        prefix: First part of every file name.
        fixes: Boundaries set by hand.
        picture: Settings of the picture search.
        sound: Settings of the sound boundaries.
        use_sound: False keeps the picture-based boundaries (v7 behaviour).
    """

    video: Path
    slots: list[Slot]
    clock: StreamClock
    prefix: str = "talk"
    fixes: list[Fix] = field(default_factory=list)
    picture: PictureSettings = field(default_factory=PictureSettings)
    sound: SoundSettings = field(default_factory=SoundSettings)
    use_sound: bool = True


@dataclass
class SplitPlan:
    """Result of the planning.

    Attributes:
        length: Length of the recording.
        talks: Talks with final boundaries.
        pieces: Files that cover the whole recording.
    """

    length: float
    talks: list[Talk]
    pieces: list[Piece]


def plan_recording(job: SplitJob, media: Media, frames: Frames, units: Units | None = None,
                   log: Callable[[str], None] = lambda line: None) -> SplitPlan:
    """Plan the pieces of one recording.

    Args:
        job: What to split.
        media: Duration, thumbnails and loudness of the recording.
        frames: Frame text and class.
        units: Receives the start and the result of every talk of the picture search.
        log: Receives the detail lines.

    Returns:
        The plan.
    """
    length = media.duration(job.video)
    cards = CardTracker(lambda second: media.thumb(job.video, second), length, job.picture)
    talks = locate(job.slots, job.clock, length, frames, cards, job.picture, log, units)
    if job.use_sound:
        by_sound(talks, lambda lo, hi: media.levels(job.video, lo, hi, job.sound.step), length,
                 lambda talk: job.clock.position(talk.slot.end), job.sound, log)
    apply_fixes(talks, job.fixes, log)
    if job.use_sound:
        mark_silent_pre(talks, lambda lo, hi: media.levels(job.video, lo, hi, 1.0), job.sound)
    return SplitPlan(length, talks, plan_pieces(talks, length, job.clock.clock_of, job.prefix))


def plan_csv(talks: list[Talk], prefix: str) -> str:
    """Render the talks as ``plan.csv`` (columns of the prototype, ``status`` and ``note`` for review).

    Args:
        talks: Talks with final boundaries.
        prefix: First part of every file name.

    Returns:
        CSV text, ``;`` separated.
    """
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\n")
    writer.writerow(["start", "end", "clip_start", "talk_start", "clip_end", "expected", "pre_s",
                     "anchor", "kind", "card_first", "card_last", "score", "status", "note", "speaker",
                     "title", "file", "evidence"])
    for talk in talks:
        writer.writerow([talk.slot.start, talk.slot.end, hms(talk.clip), hms(talk.talk), hms(talk.end),
                         hms(talk.expected), round(talk.talk - talk.clip),
                         hms(talk.anchor) if talk.anchor >= 0 else "", talk.kind,
                         hms(talk.card_first) if talk.card_first >= 0 else "",
                         hms(talk.card_last) if talk.card_last >= 0 else "", f"{talk.score:.2f}",
                         talk.status, talk.note, talk.slot.speaker, talk.slot.title,
                         f"{talk_stem(prefix, talk.slot)}.mp4", talk.evidence])
    return out.getvalue()


def boundary_sources(plan: SplitPlan) -> list[tuple[str, str]]:
    """Name where the start and the end of every piece come from.

    A boundary is the start, end or clip start of a talk (``picture``,
    ``schedule``, ``sound``, ``hand``), a labelled part (``hand``) or an end
    of the recording (``stream``).

    Args:
        plan: The plan.

    Returns:
        ``(start source, end source)`` per piece.
    """
    known: dict[float, str] = {0.0: "stream", round(plan.length, 3): "stream"}
    for talk in plan.talks:
        known.setdefault(round(talk.clip, 3), talk.clip_source)
        for position, _label in talk.parts:
            known.setdefault(round(position, 3), "hand")
        known[round(talk.talk, 3)] = talk.start_source
        known[round(talk.end, 3)] = talk.end_source
    return [(known.get(round(p.start, 3), "schedule"), known.get(round(p.end, 3), "schedule"))
            for p in plan.pieces]


def plan_json(plan: SplitPlan) -> dict[str, object]:
    """Describe a plan as JSON data (answer of the worker action).

    Args:
        plan: The plan.

    Returns:
        Length, talks and pieces with positions in seconds.
    """
    return {
        "length": plan.length,
        "talks": [{"slot": t.slot.start, "speaker": t.slot.speaker, "title": t.slot.title,
                   "clip": t.clip, "talk": t.talk, "end": t.end, "anchor": t.anchor, "kind": t.kind,
                   "card_first": t.card_first, "card_last": t.card_last, "status": t.status,
                   "note": t.note, "parts": [list(p) for p in t.parts], "pre_silent": t.pre_silent,
                   "start_source": t.start_source, "end_source": t.end_source, "clip_source": t.clip_source}
                  for t in plan.talks],
        "pieces": [{"start": p.start, "end": p.end, "name": p.name, "title": p.title,
                    "artist": p.artist, "kind": p.kind, "slot": p.slot,
                    "start_source": source[0], "end_source": source[1]}
                   for p, source in zip(plan.pieces, boundary_sources(plan))],
    }
