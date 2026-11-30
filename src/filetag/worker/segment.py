"""Worker action ``segment``: plan (and cut) one recording along its timetable on this host.

The recording stays where it lies (rule R3 of the concept): the action runs
on the host of the file and the model. Human-readable progress goes to
standard error in units (dev-conventions v24): one block per talk of the
picture search, one per piece when cutting, counts and total time at the end.
Standard output gets the plan as one JSON object for the controller.

Files in the work folder: ``frames.json`` (cached model answers, re-usable
by later runs), ``plan.csv`` (one line per talk, with ``status`` and
``note`` for review), ``pieces.csv`` (the files that cover the recording).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO

from filetag.core.home import Home
from filetag.core.output import Look, clock_text, wants_colour
from filetag.split.cutter import CutReport, cut_pieces
from filetag.split.fixes import Fix, parse_fixes
from filetag.split.frames import CACHE_NAME, FrameCache, FrameModel, ollama_ask
from filetag.split.pieces import Piece, Talk, pieces_csv, safe
from filetag.split.plan import SplitJob, SplitPlan, plan_csv, plan_json, plan_recording
from filetag.split.timetable import Slot, StreamClock, hms, parse_timetable
from filetag.worker.errors import WorkerError
from filetag.worker.media import MediaTools
from filetag.worker.ollama import OllamaClient

TRANSFER = "transfer"
MARKER = ".filetag-transfer"
BLOCK = 1024 * 1024


def add_parser(sub: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add the action ``segment`` to the worker command line.

    Args:
        sub: Sub-parsers of ``filetag-worker``.
    """
    parser = sub.add_parser("segment", help="split a recording on this host along its timetable")
    parser.add_argument("video", type=Path, help="recording on this host")
    parser.add_argument("--timetable", type=Path, default=None,
                        help="CSV start;end;speaker;title;kind (local times)")
    parser.add_argument("--stdin", action="store_true",
                        help='read timetable and fixes as JSON {"timetable": ..., "fixes": ...} '
                             "from standard input (filetag split)")
    parser.add_argument("--day", required=True, help="date of the event, YYYY-MM-DD")
    parser.add_argument("--stream-start", required=True,
                        help="UTC start of the stream, 'YYYY-MM-DD HH:MM:SS' (yt-dlp release_timestamp)")
    parser.add_argument("--tz", default="Europe/Berlin", help="time zone of the timetable")
    parser.add_argument("--model", required=True, help="vision model in Ollama")
    parser.add_argument("--workdir", type=Path, default=None,
                        help="folder for frames.json, plan.csv and pieces.csv; "
                             "default <state folder>/split/<recording name>")
    parser.add_argument("--fixes", type=Path, default=None,
                        help="boundaries set by hand; default <workdir>/fixes.csv if it exists")
    parser.add_argument("--prefix", default="talk", help="first part of the file names")
    parser.add_argument("--event", default="", help="album tag of the cut files")
    parser.add_argument("--import-prototype", type=Path, default=None, metavar="FOLDER",
                        help="take over ocr.json and kind.json of aicd_split, answered by --model")
    parser.add_argument("--no-sound", action="store_true", help="picture-based boundaries only")
    parser.add_argument("--cut", action="store_true", help="cut the pieces after planning")
    parser.add_argument("--outdir", type=Path, default=None,
                        help="folder for the cut files; default <workdir>/pieces")
    parser.add_argument("--transfer", action="store_true",
                        help=f"cut into <workdir>/{TRANSFER}, a folder that filetag-worker pieces drop "
                             "may empty after the copy to another host")
    parser.add_argument("--checksums", action="store_true", help="add size and SHA-256 of every cut file")


def sha256(path: Path) -> str:
    """Compute the SHA-256 of a file.

    Args:
        path: The file.

    Returns:
        Hex digest.
    """
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(BLOCK), b""):
            digest.update(block)
    return digest.hexdigest()


def default_workdir(video: Path) -> Path:
    """Choose the work folder of a recording on this host.

    Args:
        video: Recording.

    Returns:
        ``<state folder>/split/<recording name>``.
    """
    return Home().root / "split" / (safe(video.stem, 80) or "recording")


class _TalkUnits:
    """Prints one unit per talk of the picture search.

    Attributes:
        look: Line builder.
        say: Writes one line.
        started: Start time of the current talk.
        frames: Frame model, for the number of questions.
        asked: Questions asked before the current talk.
    """

    def __init__(self, look: Look, say: Callable[[str], None], frames: FrameModel) -> None:
        """Store the output.

        Args:
            look: Line builder.
            say: Writes one line.
            frames: Frame model.
        """
        self.look = look
        self.say = say
        self.frames = frames
        self.started = 0.0
        self.asked = 0

    def begin(self, number: int, total: int, slot: Slot) -> None:
        """Name the talk before its progress.

        Args:
            number: Number of the talk.
            total: Number of talks.
            slot: Timetable line.
        """
        self.started = time.monotonic()
        self.asked = self.frames.asked
        self.say(self.look.stage(f"Talk {number}/{total}", f"{slot.start}  {slot.speaker[:50]}"))

    def end(self, talk: Talk) -> None:
        """Print the result line of the talk.

        Args:
            talk: Talk with picture-based boundaries.
        """
        took = clock_text(time.monotonic() - self.started)
        asked = self.frames.asked - self.asked
        card = (f"card {hms(talk.card_first)}-{hms(talk.card_last)}" if talk.card_first >= 0
                else f"anchor {hms(talk.anchor)} ({talk.kind})" if talk.anchor >= 0 else "no anchor")
        self.say(self.look.passed(f"located: {card}, start {hms(talk.talk)}", f"{took}, {asked} new question(s)"))
        if talk.note:
            self.say(self.look.note(f"CHECK: {talk.note}"))


class SegmentAction:
    """Runs the action; media, model client and output are injectable for tests.

    Attributes:
        media: ffmpeg/ffprobe wrapper.
        client: Ollama client.
        err: Stream of the human-readable progress.
        out: Stream of the JSON answer.
        inp: Stream of the ``--stdin`` input.
    """

    def __init__(self, media: MediaTools | None = None, client: OllamaClient | None = None,
                 err: TextIO | None = None, out: TextIO | None = None, inp: TextIO | None = None) -> None:
        """Wire the parts.

        Args:
            media: ffmpeg/ffprobe wrapper.
            client: Ollama client.
            err: Stream of the progress; default standard error.
            out: Stream of the JSON answer; default standard output.
            inp: Stream of the ``--stdin`` input; default standard input.
        """
        self.inp = inp or sys.stdin
        self.media = media or MediaTools()
        self.client = client
        self.err = err or sys.stderr
        self.out = out or sys.stdout
        self.look = Look(wants_colour(self.err))

    def say(self, line: str) -> None:
        """Write one progress line.

        Args:
            line: The line.
        """
        print(line, file=self.err, flush=True)

    def _frames(self, args: argparse.Namespace, client: OllamaClient) -> FrameModel:
        """Prepare the cached frame model.

        Args:
            args: Command line.
            client: Ollama client.

        Returns:
            The frame model.

        Raises:
            WorkerError: The model cannot see pictures.
        """
        cache = FrameCache(args.workdir / CACHE_NAME)
        if args.import_prototype is not None:
            texts, kinds = cache.import_prototype(args.import_prototype, args.model)
            cache.save()
            self.say(self.look.info(f"imported {texts} frame text(s) and {kinds} frame class(es) "
                                    f"of {args.import_prototype} as answers of {args.model}"))
        capabilities = client.capabilities(args.model)
        if "vision" not in capabilities:
            raise WorkerError(f"{args.model} cannot read pictures (capabilities: {', '.join(capabilities) or 'none'})")
        video = args.video
        return FrameModel(args.model, cache, lambda second: self.media.jpeg(video, second),
                          ollama_ask(client, args.model, "thinking" in capabilities))

    def _texts(self, args: argparse.Namespace) -> tuple[str, str | None, str]:
        """Read timetable and fixes from standard input or from files.

        Args:
            args: Command line.

        Returns:
            Timetable text, fixes text or None, and where the fixes came from.

        Raises:
            WorkerError: Nothing to read, unreadable files or malformed input.
        """
        if args.stdin:
            try:
                data = json.loads(self.inp.read())
                return str(data["timetable"]), data.get("fixes") or None, "the controller"
            except (ValueError, KeyError, TypeError) as exc:
                raise WorkerError(f"standard input holds no timetable: {exc}") from exc
        if args.timetable is None:
            raise WorkerError("give --timetable or --stdin")
        fixes_path = args.fixes or args.workdir / "fixes.csv"
        try:
            table = args.timetable.expanduser().read_text(encoding="utf-8")
        except OSError as exc:
            raise WorkerError(f"timetable or clock unusable: {exc}") from exc
        if args.fixes is None and not fixes_path.exists():
            return table, None, ""
        try:
            return table, fixes_path.read_text(encoding="utf-8"), str(fixes_path)
        except OSError as exc:
            raise WorkerError(f"fixes unreadable: {exc}") from exc

    def _job(self, args: argparse.Namespace) -> SplitJob:
        """Read timetable, clock and fixes.

        Args:
            args: Command line.

        Returns:
            The job.

        Raises:
            WorkerError: A file is missing or malformed.
        """
        table, fixes_text, origin = self._texts(args)
        try:
            slots = parse_timetable(table)
            start = datetime.strptime(args.stream_start, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            clock = StreamClock(start, args.day, args.tz)
            clock.position("00:00")
        except ValueError as exc:
            raise WorkerError(f"timetable or clock unusable: {exc}") from exc
        fixes: list[Fix] = []
        if fixes_text is not None:
            fixes = parse_fixes(fixes_text, lambda line: self.say(self.look.note(line)))
            self.say(self.look.info(f"{len(fixes)} boundary(ies) set by hand from {origin}"))
        return SplitJob(args.video, slots, clock, args.prefix, fixes, use_sound=not args.no_sound)

    @staticmethod
    def _outdir(args: argparse.Namespace) -> Path:
        """Choose the folder of the cut files.

        Args:
            args: Command line.

        Returns:
            ``<workdir>/transfer`` with ``--transfer``, else ``--outdir`` or ``<workdir>/pieces``.
        """
        if args.transfer:
            return Path(args.workdir) / TRANSFER
        return Path(args.outdir).expanduser() if args.outdir else Path(args.workdir) / "pieces"

    def _cut(self, args: argparse.Namespace, pieces: list[Piece]) -> CutReport:
        """Cut the pieces in units.

        Args:
            args: Command line.
            pieces: Planned files.

        Returns:
            What happened.
        """
        folder = self._outdir(args)
        if args.transfer:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / MARKER).write_text("cut files waiting for the copy to another host\n", encoding="utf-8")
        self.say(self.look.title(f"Cutting {len(pieces)} piece(s) into {folder}"))
        started = [time.monotonic()]

        def cut_one(piece: Piece, target: Path) -> None:
            started[0] = time.monotonic()
            self.say(self.look.stage(f"Piece {pieces.index(piece) + 1}/{len(pieces)}", piece.name))
            self.media.cut(args.video, piece.start, piece.end, target,
                           {"title": piece.title, "artist": piece.artist, "album": args.event})

        def report(number: int, total: int, piece: Piece, outcome: str) -> None:
            if outcome == "kept":
                self.say(self.look.stage(f"Piece {number}/{total}", piece.name))
                self.say(self.look.passed("kept: boundaries unchanged"))
                return
            text = "written" if outcome == "written" else "written; the old file went to geloescht"
            self.say(self.look.passed(f"{text}: {hms(piece.start)}-{hms(piece.end)}",
                                      clock_text(time.monotonic() - started[0])))

        return cut_pieces(pieces, folder, cut_one, report)

    def _answer(self, args: argparse.Namespace, plan: SplitPlan, cut: bool) -> dict[str, object]:
        """Build the JSON answer; with ``--checksums`` or ``--transfer`` hash every cut file.

        Args:
            args: Command line.
            plan: The plan.
            cut: True when the pieces were cut.

        Returns:
            Plan, work folder, and for a cut the folder and the files.
        """
        answer = plan_json(plan)
        answer["workdir"] = str(args.workdir)
        if cut:
            folder = self._outdir(args)
            answer["outdir"] = str(folder)
            if args.checksums or args.transfer:
                started = time.monotonic()
                answer["files"] = [{"name": piece.name, "size": (folder / piece.name).stat().st_size,
                                    "sha256": sha256(folder / piece.name)} for piece in plan.pieces]
                self.say(self.look.passed(f"checksums of {len(plan.pieces)} file(s)",
                                          clock_text(time.monotonic() - started)))
        return answer

    def run(self, args: argparse.Namespace) -> int:
        """Plan, optionally cut, print the plan.

        Args:
            args: Command line of the action.

        Returns:
            0 when the plan (and the cut) is complete, 1 on an error.
        """
        began = time.monotonic()
        args.video = Path(args.video).expanduser()
        args.workdir = Path(args.workdir).expanduser() if args.workdir else default_workdir(args.video)
        if args.import_prototype is not None:
            args.import_prototype = Path(args.import_prototype).expanduser()
        try:
            args.workdir.mkdir(parents=True, exist_ok=True)
            job = self._job(args)
            frames = self._frames(args, self.client or OllamaClient())
            talks = [slot for slot in job.slots if slot.kind == "talk"]
            self.say(self.look.title(f"Planning {len(talks)} talk(s) of {args.video.name} with {args.model}"))
            for number, slot in enumerate(talks, 1):
                self.say(self.look.info(f"{number:>3}  {slot.start}  {slot.speaker[:40]}  {slot.title[:40]}"))
            try:
                plan = plan_recording(job, self.media, frames, _TalkUnits(self.look, self.say, frames),
                                      lambda line: self.say(self.look.detail(line)))
            finally:
                frames.cache.save()
            (args.workdir / "plan.csv").write_text(plan_csv(plan.talks, args.prefix), encoding="utf-8")
            self.say(self.look.title(f"{len(plan.pieces)} piece(s) cover {hms(plan.length)}"))
            for piece in plan.pieces:
                self.say(self.look.info(f"{hms(piece.start):>8} - {hms(piece.end):>8}  "
                                        f"{(piece.end - piece.start) / 60:5.1f}m  {piece.name}"))
            (args.workdir / "pieces.csv").write_text(pieces_csv(plan.pieces), encoding="utf-8")
            report = self._cut(args, plan.pieces) if args.cut else None
            answer = self._answer(args, plan, report is not None)
        except (WorkerError, OSError, ValueError) as exc:
            self.say(self.look.failed(f"failed: {exc}"))
            self.say(self.look.title(f"Result  {self.look.word(False)}  {clock_text(time.monotonic() - began)} total"))
            return 1
        checks = sum(1 for talk in plan.talks if talk.note)
        line = (f"Result: {len(plan.talks)} talk(s) located, {checks} CHECK, {len(plan.pieces)} piece(s), "
                f"{frames.asked} new model question(s)")
        if report is not None:
            line += f", {len(report.written)} written, {len(report.kept)} kept, {len(report.moved)} moved"
        self.say(self.look.title(f"Result  {self.look.word(True)}"))
        self.say(self.look.info(f"{line} - {clock_text(time.monotonic() - began)} total"))
        self.say(self.look.detail(f"plan: {args.workdir / 'plan.csv'}"))
        print(json.dumps(answer, sort_keys=True), file=self.out)
        return 0
