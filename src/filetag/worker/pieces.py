"""Worker action ``pieces``: hand cut files to the controller and clear the transfer folder.

``send FOLDER NAME`` writes one file to standard output; ``drop FOLDER NAME ...``
deletes copied files. Both accept only names listed in ``FOLDER/pieces.csv``
and plain file names. ``drop`` works only in a folder marked as transfer
folder by ``filetag-worker segment --transfer``: a copy that left for another
host leaves no traces (rule R4), and no other file of the owner can be
removed this way.
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from pathlib import Path
from typing import BinaryIO, TextIO

from filetag.worker.errors import WorkerError
from filetag.worker.segment import MARKER


def add_parser(sub: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add the action ``pieces`` to the worker command line.

    Args:
        sub: Sub-parsers of ``filetag-worker``.
    """
    parser = sub.add_parser("pieces", help="send or drop cut files of a split")
    parser.add_argument("what", choices=("send", "drop"), help="send one file to standard output, "
                        "or delete copied files of a transfer folder")
    parser.add_argument("folder", type=Path, help="folder with pieces.csv")
    parser.add_argument("names", nargs="+", help="file names listed in pieces.csv")


def listed(folder: Path) -> set[str]:
    """Read the file names of a cut folder.

    Args:
        folder: Folder with ``pieces.csv``.

    Returns:
        The names.

    Raises:
        WorkerError: There is no ``pieces.csv``.
    """
    try:
        with (folder / "pieces.csv").open(encoding="utf-8") as handle:
            return {row["file"] for row in csv.DictReader(handle, delimiter=";")}
    except OSError as exc:
        raise WorkerError(f"{folder} holds no pieces.csv") from exc


def _checked(folder: Path, names: list[str]) -> list[Path]:
    """Accept only plain names listed in the folder.

    Args:
        folder: Cut folder.
        names: Requested names.

    Returns:
        The paths.

    Raises:
        WorkerError: A name is no plain file name or not listed.
    """
    known = listed(folder)
    for name in names:
        if Path(name).name != name or name not in known:
            raise WorkerError(f"{name} is no piece of {folder}")
    return [folder / name for name in names]


def send(folder: Path, name: str, out: BinaryIO) -> None:
    """Copy one cut file to a stream.

    Args:
        folder: Cut folder.
        name: File name.
        out: Target stream.

    Raises:
        WorkerError: Unknown name or unreadable file.
    """
    path = _checked(folder, [name])[0]
    try:
        with path.open("rb") as handle:
            shutil.copyfileobj(handle, out, 1024 * 1024)
    except OSError as exc:
        raise WorkerError(f"{name} cannot be read: {exc}") from exc
    out.flush()


def drop(folder: Path, names: list[str]) -> list[str]:
    """Delete copied files of a transfer folder; the empty folder goes too.

    Args:
        folder: Transfer folder.
        names: Copied files.

    Returns:
        The deleted names.

    Raises:
        WorkerError: The folder is no transfer folder, or a name is not listed.
    """
    if not (folder / MARKER).is_file():
        raise WorkerError(f"{folder} is no transfer folder of filetag; nothing is deleted there")
    paths = _checked(folder, names)
    gone = []
    for path in paths:
        if path.exists():
            path.unlink()
            gone.append(path.name)
    if not any(p.suffix == ".mp4" for p in folder.iterdir()):
        for leftover in (folder / "pieces.csv", folder / MARKER):
            leftover.unlink(missing_ok=True)
        if not any(folder.iterdir()):
            folder.rmdir()
    return gone


def run(args: argparse.Namespace, out: BinaryIO | None = None, err: TextIO | None = None) -> int:
    """Run the action.

    Args:
        args: Command line of the action.
        out: Binary standard output (``send``) or JSON target (``drop``).
        err: Standard error.

    Returns:
        0 on success, 1 on an error.
    """
    target = out or sys.stdout.buffer
    errors = err or sys.stderr
    folder = Path(args.folder).expanduser()
    try:
        if args.what == "send":
            if len(args.names) != 1:
                raise WorkerError("send takes exactly one name")
            send(folder, args.names[0], target)
        else:
            target.write(json.dumps({"dropped": drop(folder, args.names)}).encode() + b"\n")
            target.flush()
    except WorkerError as exc:
        print(f"filetag-worker: {exc}", file=errors)
        return 1
    return 0
