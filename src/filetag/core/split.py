"""Command ``filetag split``: split a recording on the host where it lies, keep the pieces where wanted.

The controller reads timetable and fixes here, starts ``filetag-worker
segment`` on the host of the recording (rule R3: the recording is not
copied) and passes both texts on standard input. The worker's progress goes
straight to this terminal. When the pieces are cut, rule R5 decides where
they stay:

* ``worker``: on the host of the recording;
* ``local``: copied to this machine, checked by SHA-256, then removed from
  the transfer folder of the worker (rule R4: no traces);
* ``both``: copied and checked, the worker keeps its files.

The plan and the source of every boundary go into the table ``segments``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import socket
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from filetag.core.database import Database
from filetag.core.output import Look, clock_text, wants_colour
from filetag.core.settings import STORE_CHOICES, Settings
from filetag.core.transport import LOCAL, WorkerTransport
from filetag.split.cutter import park
from filetag.split.fixes import parse_fixes
from filetag.split.pieces import safe
from filetag.split.timetable import parse_timetable

ANSWERS = {"w": "worker", "worker": "worker", "l": "local", "local": "local", "b": "both", "both": "both"}


def add_parser(sub: Any) -> None:
    """Add ``filetag split`` to the command line.

    Args:
        sub: Sub-parsers of ``filetag``.
    """
    split = sub.add_parser("split", help="split a recording along its timetable on the host where it lies")
    split.add_argument("video", help="path of the recording on its host")
    split.add_argument("--timetable", type=Path, required=True,
                       help="CSV on this machine: start;end;speaker;title;kind (local times)")
    split.add_argument("--day", required=True, help="date of the event, YYYY-MM-DD")
    split.add_argument("--stream-start", required=True,
                       help="UTC start of the stream, 'YYYY-MM-DD HH:MM:SS' (yt-dlp release_timestamp)")
    split.add_argument("--fixes", type=Path, default=None, help="CSV on this machine with boundaries set by hand")
    split.add_argument("--host", default=None, help="host of the recording; default split.host, then analyze.host")
    split.add_argument("--model", default=None, help="vision model; default split.model, then analyze.model")
    split.add_argument("--tz", default=None, help="time zone of the timetable; default split.tz")
    split.add_argument("--prefix", default="talk", help="first part of the file names")
    split.add_argument("--event", default="", help="album tag of the cut files")
    split.add_argument("--workdir", default=None, help="work folder on the host of the recording; "
                       "default <state folder>/split/<recording name> there")
    split.add_argument("--import-prototype", default=None, metavar="FOLDER",
                       help="folder on the host of the recording with ocr.json and kind.json of aicd_split")
    split.add_argument("--no-sound", action="store_true", help="picture-based boundaries only")
    split.add_argument("--cut", action="store_true", help="cut the pieces after planning")
    split.add_argument("--store", choices=STORE_CHOICES, default=None,
                       help="where cut pieces stay (rule R5); default split.store")
    split.add_argument("--worker-dir", default=None,
                       help="folder for the pieces on the host of the recording; default <workdir>/pieces")
    split.add_argument("--local-dir", type=Path, default=None,
                       help="folder on this machine for copies; default <split.local_dir>/<recording name>")
    split.add_argument("--worker", default=None, help="worker program, for tests")
    split.add_argument("--db", default=None, help="database file")


class SplitCommand:
    """Runs ``filetag split``.

    Attributes:
        settings: Settings file.
        database: Path of the database.
        ask: Reads the answer to a question.
        interactive: True when a question can be answered.
        look: Line builder for standard error.
        transport_for: Builds the transport to a host.
    """

    def __init__(self, settings: Settings, database: str, ask: Callable[[str], str],
                 interactive: bool | None = None,
                 transport_for: Callable[[str, str | None], WorkerTransport] = WorkerTransport) -> None:
        """Wire the parts.

        Args:
            settings: Settings file.
            database: Path of the database.
            ask: Reads the answer to a question.
            interactive: True when a question can be answered; default: standard input is a terminal.
            transport_for: Builds the transport to a host.
        """
        self.settings = settings
        self.database = database
        self.ask = ask
        self.interactive = sys.stdin.isatty() if interactive is None else interactive
        self.look = Look(wants_colour(sys.stderr))
        self.transport_for = transport_for

    def say(self, line: str) -> None:
        """Write one progress line to standard error.

        Args:
            line: The line.
        """
        print(line, file=sys.stderr, flush=True)

    def _setting(self, given: str | None, key: str, fallback: str) -> str:
        """Resolve an option: command line, setting, then the fallback setting.

        Args:
            given: Value of the command line.
            key: Setting of ``split``.
            fallback: Setting used when ``key`` is empty.

        Returns:
            The value.
        """
        return given or str(self.settings.get(key)) or str(self.settings.get(fallback))

    def _store(self, args: argparse.Namespace, host: str) -> str:
        """Decide where cut pieces stay (rule R5).

        Args:
            args: Command line.
            host: Host of the recording.

        Returns:
            ``worker``, ``local`` or ``both``.

        Raises:
            RuntimeError: The question cannot be asked.
        """
        if host == LOCAL:
            return "worker"
        store = args.store or str(self.settings.get("split.store"))
        if store != "ask":
            return store
        if not self.interactive:
            raise RuntimeError("where shall the pieces stay? give --store worker|local|both "
                               "or set split.store")
        while True:
            answer = self.ask(f"Keep the pieces on [w]orker {host}, [l]ocal on this machine, or [b]oth? ")
            if answer.strip().lower() in ANSWERS:
                return ANSWERS[answer.strip().lower()]

    def _worker_args(self, args: argparse.Namespace, model: str, store: str) -> list[str]:
        """Build the arguments of ``filetag-worker segment``.

        Args:
            args: Command line.
            model: Vision model.
            store: Where the pieces stay.

        Returns:
            The arguments after the action name.
        """
        argv = [args.video, "--stdin", "--day", args.day, "--stream-start", args.stream_start,
                "--tz", args.tz or str(self.settings.get("split.tz")), "--model", model, "--prefix", args.prefix]
        for option, value in (("--event", args.event), ("--workdir", args.workdir),
                              ("--import-prototype", args.import_prototype)):
            if value:
                argv += [option, value]
        if args.no_sound:
            argv.append("--no-sound")
        if args.cut:
            argv.append("--cut")
            if store == "local":
                argv.append("--transfer")
            else:
                argv += ["--outdir", args.worker_dir] if args.worker_dir else []
                argv += ["--checksums"] if store == "both" else []
        return argv

    def _copy(self, transport: WorkerTransport, answer: dict[str, Any], target: Path) -> tuple[int, int]:
        """Copy the cut pieces to this machine, checked by SHA-256 (one unit per file).

        A local file with the same checksum is kept; a different one moves to
        ``geloescht`` first.

        Args:
            transport: Way to the worker.
            answer: Answer of the worker with ``outdir`` and ``files``.
            target: Folder on this machine.

        Returns:
            Number of copied and kept files.

        Raises:
            RuntimeError: A copy differs from the worker's file.
        """
        files = answer["files"]
        target.mkdir(parents=True, exist_ok=True)
        self.say(self.look.title(f"Copying {len(files)} piece(s) to {target}"))
        copied = kept = 0
        for number, item in enumerate(files, 1):
            started = time.monotonic()
            self.say(self.look.stage(f"Piece {number}/{len(files)}", item["name"]))
            path = target / item["name"]
            if path.exists() and _sha256(path) == item["sha256"]:
                kept += 1
                self.say(self.look.passed("kept: same SHA-256 on this machine"))
                continue
            part = target / (item["name"] + ".part")
            if _fetch(transport, answer["outdir"], item["name"], part) != item["sha256"] \
                    or part.stat().st_size != item["size"]:
                part.unlink()
                raise RuntimeError(f"the copy of {item['name']} differs from the file on the worker")
            if path.exists():
                park(path)
            part.replace(path)
            copied += 1
            self.say(self.look.passed(f"copied: {item['size'] / 1e9:.2f} GB, SHA-256 equal",
                                      clock_text(time.monotonic() - started)))
        return copied, kept

    def _record(self, host: str, video: str, answer: dict[str, Any], stored: list[str]) -> int:
        """Store the plan in the database.

        Args:
            host: Host of the recording.
            video: Path of the recording there.
            answer: Answer of the worker.
            stored: Where the pieces are, e.g. ``worker:/path``; empty without cut.

        Returns:
            Id of the run.
        """
        status = {talk["slot"]: (talk["status"], talk["note"]) for talk in answer["talks"]}
        rows = [{"name": p["name"], "kind": p["kind"], "slot": p["slot"], "speaker": p["artist"],
                 "title": p["title"], "start": p["start"], "end": p["end"], "start_source": p["start_source"],
                 "end_source": p["end_source"], "status": status.get(p["slot"], ("ok", ""))[0],
                 "note": status.get(p["slot"], ("ok", ""))[1], "stored": " ".join(stored)}
                for p in answer["pieces"]]
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with Database(self.database) as db:
            run_id = db.start_run("split", socket.gethostname(), f"{host}:{video}", now)
            db.add_segments(run_id, host, video, rows)
            db.finish_run(run_id, "done", datetime.now(timezone.utc).isoformat(timespec="seconds"))
        return run_id

    def run(self, args: argparse.Namespace) -> int:
        """Plan, cut, store and record one recording.

        Args:
            args: Command line.

        Returns:
            0 on success, 1 when the worker or a copy failed.

        Raises:
            RuntimeError: Options or files are unusable.
            OSError: Timetable or fixes cannot be read.
            ValueError: Timetable malformed.
        """
        began = time.monotonic()
        host = self._setting(args.host, "split.host", "analyze.host")
        model = self._setting(args.model, "split.model", "analyze.model")
        table = args.timetable.expanduser().read_text(encoding="utf-8")
        parse_timetable(table)
        fixes = args.fixes.expanduser().read_text(encoding="utf-8") if args.fixes else None
        if fixes is not None:
            parse_fixes(fixes, lambda line: self.say(self.look.note(line)))
        store = self._store(args, host) if args.cut else ""
        transport = self.transport_for(host, args.worker)
        self.say(self.look.info(f"split of {args.video} on {host} with {model}"
                                + (f"; pieces stay: {store}" if store else "")))
        try:
            answer = transport.ask("segment", *self._worker_args(args, model, store), show_progress=True,
                                   data=json.dumps({"timetable": table, "fixes": fixes}))
            stored: list[str] = []
            if args.cut and store in ("worker", "both"):
                stored.append(f"{host}:{answer['outdir']}")
            if args.cut and store in ("local", "both"):
                target = (args.local_dir or Path(str(self.settings.get("split.local_dir")))
                          / (safe(Path(args.video).stem, 80) or "recording")).expanduser()
                copied, kept = self._copy(transport, answer, target)
                stored.append(f"local:{target}")
                if store == "local":
                    transport.ask("pieces", "drop", answer["outdir"], *[f["name"] for f in answer["files"]])
                    self.say(self.look.info(f"transfer folder on {host} emptied (rule R4)"))
                self.say(self.look.info(f"{copied} copied, {kept} kept on this machine"))
        except RuntimeError as exc:
            self.say(self.look.failed(f"failed: {exc}"))
            self.say(self.look.title(f"Result  {self.look.word(False)}  {clock_text(time.monotonic() - began)} total"))
            return 1
        run_id = self._record(host, args.video, answer, stored)
        checks = sum(1 for talk in answer["talks"] if talk["note"])
        self.say(self.look.title(f"Result  {self.look.word(True)}"))
        self.say(self.look.info(f"Result: {len(answer['talks'])} talk(s), {checks} CHECK, "
                                f"{len(answer['pieces'])} piece(s), run {run_id} in the database"
                                + (f", pieces: {' and '.join(stored)}" if stored else "")
                                + f" - {clock_text(time.monotonic() - began)} total"))
        return 0


def _fetch(transport: WorkerTransport, folder: str, name: str, part: Path) -> str:
    """Receive one piece into a file.

    Args:
        transport: Way to the worker.
        folder: Cut folder on the worker.
        name: File name.
        part: File to write.

    Returns:
        SHA-256 of the received data.
    """
    digest = hashlib.sha256()
    with part.open("wb") as handle:
        def write(block: bytes) -> None:
            """Hash and store one block.

            Args:
                block: Data.
            """
            digest.update(block)
            handle.write(block)
        transport.receive("pieces", "send", folder, name, write=write)
    return digest.hexdigest()


def _sha256(path: Path) -> str:
    """Compute the SHA-256 of a file.

    Args:
        path: The file.

    Returns:
        Hex digest.
    """
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()
