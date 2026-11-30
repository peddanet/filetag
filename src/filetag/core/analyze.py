"""Sends video files to a worker and stores the results."""
from __future__ import annotations

import hashlib
import os
import socket
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from filetag.core.database import Database
from filetag.core.entry import ScanEntry
from filetag.core.filekind import KindClassifier
from filetag.core.fingerprint import Fingerprinter
from filetag.core.home import Home
from filetag.core.indexer import utc_now
from filetag.core.output import Look, clock_text
from filetag.core.scanner import Scanner
from filetag.core.transport import LOCAL, Progress, WorkerTransport
from filetag.protocol import Job

BLOCK = 1024 * 1024
# When this many files in a row fail with the same error, the run asks the
# worker for its models: if the worker or Ollama is not reachable or the model
# is missing, every further file would fail the same way and the run stops;
# otherwise the files themselves are faulty and the run goes on.
SAME_ERROR_LIMIT = 3
PROMPT_FILES = {"caption_prompt": "caption.txt", "summary_prompt": "summary.txt"}


@dataclass(frozen=True)
class AnalysisRequest:
    """What the user asked for.

    Attributes:
        model: Model name.
        interval_s: Seconds between frames.
        think_every: Every n-th frame with thinking; 0 never, 1 always.
        max_frames: Upper frame limit; 0 means none.
        force: Analyse again although a result of this model exists.
        prompts: Prompt texts by option name.
    """

    model: str
    interval_s: float = 5.0
    think_every: int = 6
    max_frames: int = 0
    force: bool = False
    prompts: dict[str, str] = field(default_factory=dict)

    def options(self) -> dict[str, int | float | str]:
        """Build the job options.

        Returns:
            Options; the prompts travel only inside the job, never on a command line.
        """
        return {"model": self.model, "interval_s": self.interval_s,
                "think_every": self.think_every, "max_frames": self.max_frames, **self.prompts}


def load_prompts(home: Home, caption: str | None, summary: str | None) -> dict[str, str]:
    """Read private prompt files.

    Files named on the command line win; otherwise ``caption.txt`` and
    ``summary.txt`` in the prompt folder (``~/.config/filetag/prompts``) are
    used when they exist.

    Args:
        home: Folders of the installation.
        caption: File given for the frame prompt, or None.
        summary: File given for the summary prompt, or None.

    Returns:
        Prompt texts by job option name.
    """
    chosen = {"caption_prompt": caption, "summary_prompt": summary}
    prompts = {}
    for option, name in PROMPT_FILES.items():
        path = Path(chosen[option] or home.prompts / name)
        if chosen[option] or path.is_file():
            prompts[option] = path.read_text(encoding="utf-8").strip()
    return prompts


def size_text(size: int) -> str:
    """Write a file size for people.

    Args:
        size: Size in bytes.

    Returns:
        ``"0 bytes"``, ``"412.7 KiB"``, ``"88.1 MiB"`` or ``"1.2 GiB"``.
    """
    if size < 1024:
        return f"{size} bytes"
    value = float(size)
    for unit in ("KiB", "MiB", "GiB"):
        value /= 1024
        if value < 1024 or unit == "GiB":
            break
    return f"{value:.1f} {unit}"


def full_hash(path: str) -> str:
    """Hash a whole file; the worker verifies the transfer with it.

    Args:
        path: File to read.

    Returns:
        SHA-256 as hex digits.
    """
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        while data := source.read(BLOCK):
            digest.update(data)
    return digest.hexdigest()


class AnalysisRun:  # pylint: disable=too-many-instance-attributes
    """Analyses files one after the other.

    Attributes:
        db: Database.
        transport: Way to the worker.
        request: Options of the run.
        progress: Receives worker events.
        report: Receives every output line.
        look: Look of the lines (colours or plain).
        clock: Time stamp source.
        fingerprinter: Content id.
        classifier: File kinds.
        switched: True when the run ended to switch to a new release.
        last_error: Error of the last failed file, None after a success.
        outcome: ``done``, ``failed`` or ``skipped`` for the last file.
        failures: ``<name> (<cause>)`` of every failed file of the run.
    """

    def __init__(self, db: Database, transport: WorkerTransport, request: AnalysisRequest,
                 progress: Progress, report: Callable[[str], None],
                 clock: Callable[[], str] = utc_now, look: Look | None = None):
        """Inject the collaborators.

        Args:
            db: Database.
            transport: Way to the worker.
            request: Options of the run.
            progress: Receiver of worker events.
            report: Receiver of the output lines.
            clock: Time stamp source.
            look: Look of the lines; default plain text.
        """
        self.db = db
        self.transport = transport
        self.request = request
        self.progress = progress
        self.report = report
        self.clock = clock
        self.look = look or Look()
        self.fingerprinter = Fingerprinter()
        self.classifier = KindClassifier()
        self.switched = False
        self.last_error: str | None = None
        self.outcome = "skipped"
        self.failures: list[str] = []

    def videos(self, paths: Iterable[str]) -> list[str]:
        """Expand files and folders to the video files among them.

        Args:
            paths: Files or folders.

        Returns:
            Absolute paths in stable order.

        Raises:
            FileNotFoundError: A path does not exist.
        """
        found: list[str] = []
        for given in paths:
            path = os.path.realpath(given)
            if os.path.isdir(path):
                found.extend(sorted(entry.path for entry in Scanner().walk(path)
                                    if self.classifier.classify(entry.path)[0] == "video"))
            elif os.path.isfile(path):
                found.append(path)
            else:
                raise FileNotFoundError(f"not found: {given}")
        return found

    def _register(self, path: str, run_id: int) -> str:
        """Make sure the file is known to the database.

        Args:
            path: Absolute path.
            run_id: Current run.

        Returns:
            The file id.
        """
        info = os.stat(path)
        entry = ScanEntry(path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        file_id = self.fingerprinter.digest(path, entry.size)
        now = self.clock()
        kind, mime = self.classifier.classify(path)
        self.db.add_file(file_id, entry.size, kind, mime, path, now)
        self.db.put_location(entry, file_id, run_id, now)
        return file_id

    def _one(self, path: str, run_id: int) -> bool:
        """Analyse one file.

        Args:
            path: Absolute path.
            run_id: Current run.

        Returns:
            True when the file needs no further attention.
        """
        self.last_error = None
        self.outcome = "skipped"
        look = self.look
        if self.classifier.classify(path)[0] != "video":
            self.report(look.skipped("skipped: not a video", "0:00"))
            return True
        if os.path.getsize(path) == 0:
            self.report(look.skipped("skipped: empty file (0 bytes)", "0:00"))
            return True
        file_id = self._register(path, run_id)
        self.db.commit()
        if not self.request.force and self.db.has_analysis(file_id, self.request.model):
            self.report(look.skipped(f"skipped: already analysed with {self.request.model}", "0:00"))
            return True
        started = time.monotonic()
        job = Job(uuid.uuid4().hex, "video", os.path.getsize(path), full_hash(path),
                  self.request.options())
        result = self.transport.run_job(job, path, self.progress)
        took = clock_text(time.monotonic() - started)
        if result.status != "ok":
            self.outcome = "failed"
            cause = result.error or result.status
            self.report(look.failed(f"failed: {cause}", took))
            self.last_error = cause
            self.failures.append(f"{os.path.basename(path)} ({cause})")
            return False
        self.db.add_analysis(file_id, run_id, result, self.clock())
        self.db.commit()
        self.outcome = "done"
        frames = result.stats.get("frames")
        described = f" ({len(result.captions)} of {frames} frames)" if frames else ""
        self.report(look.passed(f"done: {result.title or '(no title)'}{described}", took))
        if result.stats.get("leak"):
            self.report(look.note(f"{self.request.model} thought on {result.stats['leak']} frame(s) "
                                  "although thinking was off; this costs time and can cut answers "
                                  "short - use a variant without thinking (for example an -instruct tag)"))
        return True

    def _result(self, counts: dict[str, int], status: str, total: int, seconds: float) -> None:
        """Print the result block of the run.

        Args:
            counts: Files per outcome.
            status: ``done`` or ``aborted``.
            total: Number of files in the list.
            seconds: Duration of the run.
        """
        look = self.look
        ok = status == "done" and not counts["failed"]
        if ok:
            head = f"{counts['done'] + counts['skipped']} of {total} file(s) handled"
        elif status != "done":
            head = "run aborted"
        else:
            head = f"{counts['failed']} of {total} file(s) failed"
        self.report(look.title(f"Result  {look.word(ok)}  {head}"))
        self.report(look.info(f"Result: {counts['done']} done, {counts['failed']} failed, "
                              f"{counts['skipped']} skipped - {clock_text(seconds)} total"
                              + ("" if status == "done" else " (run aborted)")))
        for failure in self.failures:
            self.report(look.info(f"failed: {failure}"))

    def preflight(self) -> None:
        """Ask the worker for the model before the first file and print hints.

        A thinking model used with thinking off (``think_every`` not 1) still
        thinks on many frames; the run would lose frames and be slow. A model
        that is not installed would fail on every file. The run goes on in
        both cases; the hints say what to change.
        """
        try:
            models = {str(item.get("name", "")): item for item in self.transport.models()}
        except RuntimeError as exc:
            self.report(self.look.note(f"the worker gives no model list ({exc})"))
            return
        model = models.get(self.request.model)
        if model is None:
            self.report(self.look.note(f"the model {self.request.model} is not installed on the worker; "
                                       "see: filetag models"))
        elif "thinking" in model.get("capabilities", []) and self.request.think_every != 1:
            self.report(self.look.note(f"{self.request.model} is a thinking model; it thinks even when "
                                       "thinking is off, which loses frames and is slow - prefer a "
                                       "variant without thinking (for example an -instruct tag)"))

    def backend_problem(self) -> str | None:
        """Check that the worker answers and has the requested model.

        Returns:
            What is wrong, or None when the worker and the model are usable.
        """
        try:
            names = {str(item.get("name", "")) for item in self.transport.models()}
        except RuntimeError as exc:
            return f"the worker gives no model list ({exc})"
        if self.request.model not in names:
            return f"the model {self.request.model} is not installed on the worker"
        return None

    def run(self, paths: Iterable[str], checkpoint: Callable[[], bool] | None = None) -> int:
        """Analyse all given files.

        Args:
            paths: Files or folders.
            checkpoint: Asked after every stored file (a safe point); when it
                answers True the run ends here as ``done`` for the files it
                handled and :attr:`switched` is set, so the caller can start
                the new release, which records a new run and skips the files
                analysed so far. (The database keeps the three run states of
                schema 2; a separate state would need a schema change.)

        Returns:
            0 when every file handled so far is done, otherwise 1. When
            ``SAME_ERROR_LIMIT`` files in a row fail with the same error and
            the worker or the model is not usable, the run stops as
            ``aborted``.
        """
        videos = self.videos(paths)
        look = self.look
        where = "this machine" if self.transport.host == LOCAL else self.transport.host
        self.report(look.title(f"Analysing {len(videos)} file(s) with {self.request.model} on {where}"))
        width = len(str(len(videos)))
        for number, path in enumerate(videos, 1):
            self.report(look.info(f"{number:>{width}}  {path}  {look.dim}{size_text(os.path.getsize(path))}"
                                  f"{look.reset}"))
        self.preflight()
        run_id = self.db.start_run("analyze", socket.gethostname(), None, self.clock())
        self.db.describe_run(run_id, f"worker:{self.transport.host}", self.request.model)
        failed = 0
        status = "aborted"
        same: list[str] = []
        counts = {"done": 0, "failed": 0, "skipped": 0}
        self.failures = []
        started = time.monotonic()
        try:
            for index, path in enumerate(videos):
                self.report(look.stage(f"File {index + 1}/{len(videos)}", os.path.basename(path)))
                failed += int(not self._one(path, run_id))
                counts[self.outcome] += 1
                same = [] if self.last_error is None else [
                    e for e in same if e == self.last_error] + [self.last_error]
                if len(same) >= SAME_ERROR_LIMIT:
                    problem = self.backend_problem()
                    if problem is not None:
                        self.report(look.note(f"stopped: {SAME_ERROR_LIMIT} files in a row failed with the "
                                              f"same error ({same[-1]}) and {problem}; fix it, then run "
                                              "the same command again"))
                        return 1
                    self.report(look.note(f"{SAME_ERROR_LIMIT} files in a row failed with the same "
                                          "error, but the worker and the model are usable - continuing"))
                    same = []
                if checkpoint is not None and index + 1 < len(videos) and checkpoint():
                    self.switched = True
                    break
            status = "done"
        finally:
            self.db.finish_run(run_id, status, self.clock())
            self._result(counts, status, len(videos), time.monotonic() - started)
        return 1 if failed else 0
