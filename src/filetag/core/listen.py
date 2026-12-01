"""Command ``filetag listen``: transcript, loudness and pauses of chosen windows of a recording.

The work runs on the host of the recording (rule R3: the recording is not
copied): this command starts ``filetag-worker listen`` there and shows its
progress. The transcripts stay in the work folder on that host
(``<state folder>/split/<recording name>``), next to the files of
``filetag split``; a window that was transcribed before with the same model
is not transcribed again. ``--out FILE`` also writes all windows into one
text file on this machine, in the format of the prototype ``aicd_listen`` v2.
"""
from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from filetag.core.output import Look, clock_text, wants_colour
from filetag.core.settings import Settings
from filetag.core.transport import WorkerTransport
from filetag.split.cutter import park
from filetag.split.listen import parse_window


def add_parser(sub: Any) -> None:
    """Add ``filetag listen`` to the command line.

    Args:
        sub: Sub-parsers of ``filetag``.
    """
    listen = sub.add_parser("listen", help="transcribe chosen windows of a recording on the host where it lies")
    listen.add_argument("video", help="path of the recording on its host")
    listen.add_argument("windows", nargs="+", help="START-END in H:MM:SS, e.g. 6:08:00-6:24:00")
    listen.add_argument("--host", default=None, help="host of the recording; default split.host, then analyze.host")
    listen.add_argument("--model", default=None, help="faster-whisper model; default listen.model")
    listen.add_argument("--language", default=None, help="language of the speech; default listen.language")
    listen.add_argument("--pause", type=float, default=None,
                        help="list pauses of at least this many seconds; default listen.pause")
    listen.add_argument("--workdir", default=None, help="folder of the transcripts on the host of the recording; "
                        "default <state folder>/split/<recording name> there")
    listen.add_argument("--force", action="store_true",
                        help="transcribe again; the old transcript moves to geloescht")
    listen.add_argument("--out", type=Path, default=None,
                        help="also write all windows into this text file on this machine")
    listen.add_argument("--worker", default=None, help="worker program, for tests")


class ListenCommand:
    """Runs ``filetag listen``.

    Attributes:
        settings: Settings file.
        look: Line builder for standard error.
        transport_for: Builds the transport to a host.
    """

    def __init__(self, settings: Settings,
                 transport_for: Callable[[str, str | None], WorkerTransport] = WorkerTransport) -> None:
        """Wire the parts.

        Args:
            settings: Settings file.
            transport_for: Builds the transport to a host (host, worker program).
        """
        self.settings = settings
        self.look = Look(wants_colour(sys.stderr))
        self.transport_for = transport_for

    def say(self, line: str) -> None:
        """Write one progress line to standard error.

        Args:
            line: The line.
        """
        print(line, file=sys.stderr, flush=True)

    def _worker_args(self, args: argparse.Namespace) -> list[str]:
        """Build the arguments of ``filetag-worker listen``.

        Args:
            args: Command line.

        Returns:
            The arguments after the action name.
        """
        pause = args.pause if args.pause is not None else self.settings.get("listen.pause")
        argv = [args.video, *args.windows, "--model", args.model or str(self.settings.get("listen.model")),
                "--language", args.language or str(self.settings.get("listen.language")),
                "--pause", f"{float(str(pause)):g}"]
        if args.workdir:
            argv += ["--workdir", args.workdir]
        if args.force:
            argv.append("--force")
        return argv

    def run(self, args: argparse.Namespace) -> int:
        """Transcribe the windows on the host of the recording.

        Args:
            args: Command line.

        Returns:
            0 on success, 1 when the worker failed.

        Raises:
            ValueError: A window is malformed.
        """
        began = time.monotonic()
        for text in args.windows:
            parse_window(text)
        host = (args.host or str(self.settings.get("split.host")) or str(self.settings.get("analyze.host")))
        transport = self.transport_for(host, args.worker)
        try:
            answer = transport.ask("listen", *self._worker_args(args), show_progress=True)
        except RuntimeError as exc:
            self.say(self.look.failed(f"failed: {exc}"))
            self.say(self.look.title(f"Result  {self.look.word(False)}  {clock_text(time.monotonic() - began)} total"))
            return 1
        where = f"{host}:{answer['workdir']}"
        if args.out is not None:
            target = args.out.expanduser()
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                park(target)
                self.say(self.look.note(f"the older {target.name} moved to {target.parent / 'geloescht'}"))
            lines = [line for item in answer["windows"] for line in item["lines"]]
            target.write_text("\n".join(lines) + "\n", encoding="utf-8")
            where += f" and {target}"
        self.say(self.look.info(f"transcripts of {len(answer['windows'])} window(s): {where}"
                                f" - {clock_text(time.monotonic() - began)} total"))
        return 0
