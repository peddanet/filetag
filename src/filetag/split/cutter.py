"""Cut the planned pieces into files; nothing of the owner is deleted (G9).

A piece whose file exists with the same boundaries in the previous
``pieces.csv`` is kept. A file whose boundaries changed, and a file that is
no longer a piece, is moved into the subfolder ``geloescht`` (the owner's
name for superseded files); an older file of the same name there is kept as
``<name>.~1~``, ``.~2~`` ... like ``mv --backup=numbered``.
"""
from __future__ import annotations

import csv
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from filetag.split.pieces import Piece, pieces_csv
from filetag.split.timetable import hms

ARCHIVE = "geloescht"
LISTING = "pieces.csv"

CutOne = Callable[[Piece, Path], None]


@dataclass
class CutReport:
    """What happened to the files.

    Attributes:
        written: Files cut now.
        kept: Unchanged files left in place.
        moved: Files moved to ``geloescht`` (changed or no longer a piece).
    """

    written: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    moved: list[str] = field(default_factory=list)


def park(path: Path) -> Path:
    """Move a file into the ``geloescht`` folder beside it, never overwriting.

    Args:
        path: File to move.

    Returns:
        The new path.
    """
    folder = path.parent / ARCHIVE
    folder.mkdir(exist_ok=True)
    target = folder / path.name
    if target.exists():
        number = 1
        while (folder / f"{path.name}.~{number}~").exists():
            number += 1
        target.rename(folder / f"{path.name}.~{number}~")
    path.rename(target)
    return target


def previous_bounds(folder: Path) -> dict[str, tuple[str, str]]:
    """Read the boundaries of the last cut.

    Args:
        folder: Output folder.

    Returns:
        File name to ``(start, end)`` as ``H:MM:SS``; empty without a listing.
    """
    listing = folder / LISTING
    if not listing.exists():
        return {}
    with listing.open(encoding="utf-8") as handle:
        return {row["file"]: (row["video_start"], row["video_end"])
                for row in csv.DictReader(handle, delimiter=";")}


def cut_pieces(pieces: list[Piece], folder: Path, cut_one: CutOne,
               log: Callable[[int, int, Piece, str], None] = lambda number, total, piece, outcome: None
               ) -> CutReport:
    """Bring the output folder in line with the plan.

    Args:
        pieces: Planned files.
        folder: Output folder (created if needed).
        cut_one: Cuts one piece into the given path.
        log: Receives number, total, piece and outcome once per piece: ``kept``,
            ``written``, or ``rewritten`` (the old file went to ``geloescht``).

    Returns:
        What happened.
    """
    folder.mkdir(parents=True, exist_ok=True)
    before = previous_bounds(folder)
    (folder / LISTING).write_text(pieces_csv(pieces), encoding="utf-8")
    report = CutReport()
    wanted = {piece.name for piece in pieces}
    for stale in sorted(folder.glob("*.mp4")):
        if stale.name not in wanted:
            park(stale)
            report.moved.append(stale.name)
    for number, piece in enumerate(pieces, 1):
        target = folder / piece.name
        if target.exists():
            if before.get(piece.name) == (hms(piece.start), hms(piece.end)):
                report.kept.append(piece.name)
                log(number, len(pieces), piece, "kept")
                continue
            park(target)
            report.moved.append(piece.name)
            outcome = "rewritten"
        else:
            outcome = "written"
        cut_one(piece, target)
        report.written.append(piece.name)
        log(number, len(pieces), piece, outcome)
    return report
