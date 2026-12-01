"""Worker action ``listen``: transcript, loudness and pauses of chosen windows of a recording.

Runs on the host of the recording (rule R3). The sound of every window is
decoded into memory (16 kHz mono) and transcribed by faster-whisper on the
CPU (``int8``, all cores, language German by default), as in the prototype
``aicd_listen`` v2. Progress goes to standard error in units (one per
window), the transcripts as JSON to standard output.

Each window is kept as ``<workdir>/listen-H_MM_SS-H_MM_SS-<model>.txt``. A
window that was transcribed before with the same model is read again
instead of spending CPU time; ``--force`` transcribes it again and moves
the old file to ``geloescht``. The speech model is downloaded once into the
cache folder (``~/.cache/filetag/whisper``).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import socket
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

import numpy

from filetag.core.home import Home
from filetag.core.output import Look, clock_text, wants_colour
from filetag.split.cutter import park
from filetag.split.listen import STEP, Spoken, Window, counts, parse_window, window_lines
from filetag.split.timetable import hms
from filetag.worker.errors import WorkerError
from filetag.worker.media import MediaTools
from filetag.worker.segment import default_workdir

RATE = 16000
PROGRESS_EVERY = 60.0
ModelFactory = Callable[[str, Path], Any]


def add_parser(sub: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add the action ``listen`` to the worker command line.

    Args:
        sub: Sub-parsers of ``filetag-worker``.
    """
    parser = sub.add_parser("listen", help="transcribe chosen windows of a recording on this host")
    parser.add_argument("video", type=Path, help="recording on this host")
    parser.add_argument("windows", nargs="+", help="START-END in H:MM:SS, e.g. 4:35:00-5:20:00")
    parser.add_argument("--model", default="small", help="faster-whisper model (default small)")
    parser.add_argument("--language", default="de", help="language of the speech (default de)")
    parser.add_argument("--pause", type=float, default=5.0, help="list pauses of at least this many seconds")
    parser.add_argument("--workdir", type=Path, default=None,
                        help="folder of the transcripts; default <state folder>/split/<recording name>")
    parser.add_argument("--model-dir", type=Path, default=None,
                        help="download folder of the speech models; default <cache folder>/whisper")
    parser.add_argument("--force", action="store_true",
                        help="transcribe again; the old transcript moves to geloescht")


def whisper_model(name: str, root: Path) -> Any:
    """Load a faster-whisper model for the CPU, as the prototype did.

    The import stays inside this function: it takes more than a
    second and every other worker action would pay for it.

    Args:
        name: Model size or name, e.g. ``small``.
        root: Download folder (Hugging Face cache layout).

    Returns:
        The loaded ``WhisperModel``.
    """
    from faster_whisper import WhisperModel  # pylint: disable=import-outside-toplevel
    return WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 4,
                        download_root=str(root))


def loudness(samples: numpy.ndarray, rate: int = RATE, step: float = STEP) -> list[float]:
    """Measure dBFS per step (0 = loudest, about -90 = digital silence).

    Same arithmetic as the prototype: the sum of squares is exact (64-bit
    integers), divided once, so every value equals the prototype's.

    Args:
        samples: Signed 16-bit mono samples.
        rate: Samples per second.
        step: Seconds per value.

    Returns:
        One value per full step; a trailing part shorter than ``step`` is dropped.
    """
    size = int(rate * step)
    count = len(samples) // size
    if count == 0:
        return []
    blocks = samples[:count * size].astype(numpy.int64).reshape(count, size)
    sums = (blocks * blocks).sum(axis=1)
    return [20 * math.log10(math.sqrt(int(total) / size) / 32768 + 1e-9) for total in sums]


class Transcriber:
    """Loads the speech model on first use and transcribes samples.

    Attributes:
        name: Model name.
        language: Language of the speech.
        root: Download folder of the model.
        factory: Builds the model.
        model: The loaded model, None until first use.
    """

    def __init__(self, name: str, language: str, root: Path, factory: ModelFactory = whisper_model) -> None:
        """Store the choice; nothing is loaded yet.

        Args:
            name: Model name.
            language: Language of the speech.
            root: Download folder of the model.
            factory: Builds the model.
        """
        self.name = name
        self.language = language
        self.root = root
        self.factory = factory
        self.model: Any = None

    def load(self) -> None:
        """Load the model if that has not happened yet."""
        if self.model is None:
            self.root.mkdir(parents=True, exist_ok=True)
            self.model = self.factory(self.name, self.root)

    def transcribe(self, audio: numpy.ndarray, seen: Callable[[float], None]) -> list[Spoken]:
        """Transcribe one window with the settings of the prototype.

        Args:
            audio: Samples as float32 in -1..1, 16 kHz mono.
            seen: Called with the end of every segment (seconds into the window).

        Returns:
            The segments.
        """
        self.load()
        segments, _ = self.model.transcribe(audio, language=self.language, beam_size=1,
                                            vad_filter=False, condition_on_previous_text=False)
        spoken = []
        for segment in segments:
            spoken.append(Spoken(segment.start, segment.end, segment.text))
            seen(segment.end)
        return spoken


class ListenAction:
    """Runs the action; media, transcriber and output are injectable for tests.

    Attributes:
        media: ffmpeg wrapper.
        factory: Builds the speech model.
        err: Stream of the human-readable progress.
        out: Stream of the JSON answer.
        look: Line builder.
    """

    def __init__(self, media: MediaTools | None = None, factory: ModelFactory = whisper_model,
                 err: TextIO | None = None, out: TextIO | None = None) -> None:
        """Wire the parts.

        Args:
            media: ffmpeg wrapper.
            factory: Builds the speech model.
            err: Stream of the progress; default standard error.
            out: Stream of the JSON answer; default standard output.
        """
        self.media = media or MediaTools()
        self.factory = factory
        self.err = err or sys.stderr
        self.out = out or sys.stdout
        self.look = Look(wants_colour(self.err))

    def say(self, line: str) -> None:
        """Write one progress line.

        Args:
            line: The line.
        """
        print(line, file=self.err, flush=True)

    def _transcribe(self, video: Path, window: Window, transcriber: Transcriber, minimum: float) -> list[str]:
        """Decode, measure and transcribe one window.

        Args:
            video: Recording.
            window: The window.
            transcriber: Speech model.
            minimum: Shortest listed pause in seconds.

        Returns:
            The lines of the window.
        """
        samples = numpy.frombuffer(self.media.pcm16(video, window.start, window.end), dtype=numpy.int16)
        values = loudness(samples)
        if transcriber.model is None:
            started = time.monotonic()
            self.say(self.look.detail(f"loading speech model {transcriber.name} "
                                      f"(downloaded once into {transcriber.root})"))
            transcriber.load()
            self.say(self.look.detail(f"speech model ready after {clock_text(time.monotonic() - started)}"))
        audio = samples.astype(numpy.float32) / 32768.0
        shown = [0.0]

        def seen(second: float) -> None:
            if second - shown[0] >= PROGRESS_EVERY:
                shown[0] = second
                self.say(self.look.detail(f"transcribed up to {hms(window.start + second)} "
                                          f"({second / 60:.1f} of {window.minutes:.1f} min)"))

        return window_lines(window, values, transcriber.transcribe(audio, seen), minimum)

    def _one(self, args: argparse.Namespace, number: int, total: int, window: Window,
             transcriber: Transcriber) -> dict[str, Any]:
        """Handle one window as one unit.

        Args:
            args: Command line.
            number: Number of the window.
            total: Number of windows.
            window: The window.
            transcriber: Speech model.

        Returns:
            Label, file, outcome (``done``, ``kept``, ``failed``), lines and error.
        """
        started = time.monotonic()
        path = args.workdir / window.file_name(args.model)
        self.say(self.look.stage(f"Window {number}/{total}", f"{window.label}  {window.minutes:.1f} min"))
        item: dict[str, Any] = {"window": window.label, "file": str(path), "outcome": "done", "lines": [],
                                "error": ""}
        try:
            if path.exists() and not args.force:
                item["lines"] = path.read_text(encoding="utf-8").splitlines()
                item["outcome"] = "kept"
                said, quiet = counts(item["lines"])
                self.say(self.look.passed(f"kept: transcribed before ({said} line(s), {quiet} pause(s)); "
                                          "--force transcribes again"))
                return item
            lines = self._transcribe(args.video, window, transcriber, float(args.pause))
            if path.exists():
                park(path)
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except (WorkerError, OSError, ValueError, RuntimeError) as exc:
            item.update(outcome="failed", error=str(exc))
            self.say(self.look.failed(f"failed: {exc}", clock_text(time.monotonic() - started)))
            return item
        item["lines"] = lines
        said, quiet = counts(lines)
        self.say(self.look.passed(f"done: {said} line(s), {quiet} pause(s)", clock_text(time.monotonic() - started)))
        return item

    def run(self, args: argparse.Namespace) -> int:
        """Transcribe every window, print the transcripts as JSON.

        Args:
            args: Command line of the action.

        Returns:
            0 when every window has a transcript, 1 otherwise.
        """
        began = time.monotonic()
        args.video = Path(args.video).expanduser()
        args.workdir = Path(args.workdir).expanduser() if args.workdir else default_workdir(args.video)
        root = Path(args.model_dir).expanduser() if args.model_dir else Home().cache / "whisper"
        try:
            windows = [parse_window(text) for text in args.windows]
            if not args.video.is_file():
                raise WorkerError(f"{args.video} is not a file on {socket.gethostname()}")
            args.workdir.mkdir(parents=True, exist_ok=True)
        except (WorkerError, ValueError, OSError) as exc:
            self.say(self.look.failed(f"failed: {exc}"))
            self.say(self.look.title(f"Result  {self.look.word(False)}  {clock_text(time.monotonic() - began)} total"))
            return 1
        transcriber = Transcriber(args.model, args.language, root, self.factory)
        self.say(self.look.title(f"Listening to {len(windows)} window(s) of {args.video.name} "
                                 f"with faster-whisper {args.model} on {socket.gethostname()}"))
        for number, window in enumerate(windows, 1):
            self.say(self.look.info(f"{number:>3}  {window.label}  {window.minutes:5.1f} min"))
        items = [self._one(args, number, len(windows), window, transcriber)
                 for number, window in enumerate(windows, 1)]
        tally = {outcome: sum(1 for item in items if item["outcome"] == outcome)
                 for outcome in ("done", "kept", "failed")}
        ok = tally["failed"] == 0
        self.say(self.look.title(f"Result  {self.look.word(ok)}"))
        self.say(self.look.info(f"Result: {tally['done']} done, {tally['kept']} kept, {tally['failed']} failed"
                                f" - {clock_text(time.monotonic() - began)} total"))
        self.say(self.look.detail(f"transcripts: {args.workdir}"))
        if ok:
            print(json.dumps({"workdir": str(args.workdir), "model": args.model, "windows": items},
                             sort_keys=True), file=self.out)
        return 0 if ok else 1
