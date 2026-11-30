"""``filetag models bench``: the same files with one or more models, nothing stored.

Method of handover v6, chapter 5: the same files, a fixed number of frames
(default 6), thinking off (``think_every`` 0), every file analysed again.
For each model the run prints one unit per file and afterwards asks the
worker how much of the model sat in GPU memory; the result block compares
the models: total time, time per file, described frames, frames on which a
model thought although thinking was off, GPU share.
"""
from __future__ import annotations

import os
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from filetag.core.analyze import AnalysisRequest, full_hash
from filetag.core.output import Look, clock_text
from filetag.core.transport import LOCAL, Progress, WorkerTransport
from filetag.protocol import Job

IGPU_HINT = ("if this machine has an integrated GPU (for example an AMD Radeon 890M), Ollama leaves "
             "it out unless OLLAMA_IGPU_ENABLE=1 is set for the Ollama service - see the user guide, "
             "chapter \"Use case: compare models\"")


def gpu_note(model: str, share: int | None) -> str | None:
    """Text of the note when a model did not sit fully in GPU memory.

    Args:
        model: Model name.
        share: GPU share in percent, None when the model was not loaded.

    Returns:
        The note, or None when the share is 100 % or unknown.
    """
    if share is None or share >= 100:
        return None
    return f"{model} ran {100 - share} % on the CPU ({share} % in GPU memory); {IGPU_HINT}"


def gpu_share(transport: WorkerTransport, model: str) -> int | None:
    """Ask the worker how much of a loaded model sits in GPU memory.

    Args:
        transport: Way to the worker.
        model: Model name.

    Returns:
        Percent, or None when the model is not loaded or the worker cannot tell.
    """
    try:
        loaded = transport.ask("ps")
    except RuntimeError:
        return None
    for item in loaded:
        if item.get("name") == model:
            return int(item.get("gpu_percent", 0))
    return None


@dataclass
class Score:  # pylint: disable=too-many-instance-attributes
    """Measurements of one model.

    Attributes:
        model: Model name.
        seconds: Duration per successful file.
        frames: Frames asked for, summed over the files.
        described: Frames with a usable description, summed.
        leak: Frames on which the model thought although thinking was off.
        failed: Number of failed files.
        total: Duration of all files.
        gpu: GPU share in percent after the run, None if unknown.
    """

    model: str
    seconds: list[float] = field(default_factory=list)
    frames: int = 0
    described: int = 0
    leak: int = 0
    failed: int = 0
    total: float = 0.0
    gpu: int | None = None

    def row(self, host: str) -> str:
        """One line of the comparison.

        Args:
            host: Where the model ran.

        Returns:
            Model, host, total, per file, described frames, leak, GPU share.
        """
        per_file = (f"{clock_text(min(self.seconds))}-{clock_text(max(self.seconds))}"
                    if self.seconds else "-")
        gpu = "?" if self.gpu is None else f"{self.gpu} %"
        failed = f"  {self.failed} failed" if self.failed else ""
        return (f"{self.model:<24} {host:<14} {clock_text(self.total):>7}  {per_file:<11} "
                f"{self.described:>3} of {self.frames:<3} {self.leak:>5}  {gpu:>5}{failed}")


class Bench:  # pylint: disable=too-few-public-methods
    """Runs the same files with several models.

    Attributes:
        transport: Way to the worker.
        progress: Receives worker events.
        report: Receives every output line.
        look: Look of the lines.
        clock: Monotonic clock in seconds.
    """

    def __init__(self, transport: WorkerTransport, progress: Progress, report: Callable[[str], None],
                 look: Look | None = None, clock: Callable[[], float] = time.monotonic):
        """Inject the collaborators.

        Args:
            transport: Way to the worker.
            progress: Receiver of worker events.
            report: Receiver of the output lines.
            look: Look of the lines; default plain text.
            clock: Monotonic clock in seconds.
        """
        self.transport = transport
        self.progress = progress
        self.report = report
        self.look = look or Look()
        self.clock = clock

    def _model(self, request: AnalysisRequest, files: Sequence[str]) -> Score:
        """Run all files with one model.

        Args:
            request: Options, including the model.
            files: Video files.

        Returns:
            The measurements.
        """
        look, score = self.look, Score(request.model)
        where = "this machine" if self.transport.host == LOCAL else self.transport.host
        self.report(look.title(f"Benchmark {request.model} on {where}: {len(files)} file(s), "
                               f"max {request.max_frames} frames, thinking every {request.think_every}"))
        for number, path in enumerate(files, 1):
            self.report(look.stage(f"File {number}/{len(files)}", os.path.basename(path)))
            started = self.clock()
            job = Job(uuid.uuid4().hex, "video", os.path.getsize(path), full_hash(path), request.options())
            result = self.transport.run_job(job, path, self.progress)
            took = self.clock() - started
            score.total += took
            if result.status != "ok":
                score.failed += 1
                self.report(look.failed(f"failed: {result.error or result.status}", clock_text(took)))
                continue
            frames = int(result.stats.get("frames", 0))
            leak = int(result.stats.get("leak", 0))
            score.seconds.append(took)
            score.frames += frames
            score.described += len(result.captions)
            score.leak += leak
            self.report(look.passed(f"done: {len(result.captions)} of {frames} frames, thought on {leak}: "
                                    f"{result.title or '(no title)'}", clock_text(took)))
        score.gpu = gpu_share(self.transport, request.model)
        note = gpu_note(request.model, score.gpu)
        if note:
            self.report(look.note(note))
        return score

    def run(self, files: Sequence[str], requests: Sequence[AnalysisRequest]) -> int:
        """Run every model over the same files and compare them.

        Args:
            files: Video files (not empty, each a non-empty file).
            requests: One request per model.

        Returns:
            0 when every file succeeded with every model, otherwise 1.

        Raises:
            ValueError: A file is missing, empty or not a file.
        """
        for path in files:
            if not os.path.isfile(path) or os.path.getsize(path) == 0:
                raise ValueError(f"not a non-empty file: {path}")
        scores = [self._model(request, files) for request in requests]
        look = self.look
        ok = all(score.failed == 0 for score in scores)
        self.report(look.title(f"Result  {look.word(ok)}  {len(scores)} model(s), {len(files)} file(s)"))
        self.report(look.info(f"{'model':<24} {'host':<14} {'total':>7}  {'per file':<11} "
                              f"{'described':<10} {'leak':>5}  {'GPU':>5}"))
        where = "local" if self.transport.host == LOCAL else self.transport.host
        for score in scores:
            self.report(look.info(score.row(where)))
        self.report(look.detail("leak = frames on which the model thought although thinking was off; "
                                "nothing was stored in the database"))
        return 0 if ok else 1


def describe(model: dict[str, Any]) -> list[str]:
    """Lines of ``filetag models show``.

    Args:
        model: Answer of the worker's ``show``.

    Returns:
        One line per fact.
    """
    details = model.get("details", {}) or {}
    capabilities = list(model.get("capabilities", []))
    lines = [f"model:         {model.get('name', '')}",
             f"capabilities:  {', '.join(capabilities) or '-'}",
             f"family:        {details.get('family', '-')}",
             f"parameters:    {details.get('parameter_size', '-')}",
             f"quantisation:  {details.get('quantization_level', '-')}",
             f"context:       {model.get('context_length') or '-'} tokens"]
    if "thinking" in capabilities:
        lines.append("note:          a thinking model; with thinking off it still thinks on many frames - "
                     "prefer a variant without thinking (an -instruct tag) for filetag analyze")
    if "vision" not in capabilities:
        lines.append("note:          cannot read images; not usable for filetag analyze")
    return lines
