"""Tests of ``filetag listen`` and the worker action ``listen`` (port of ``aicd_listen`` v2).

The prototype's arithmetic is written out here once more (``reference_*``)
and compared with the port on invented samples; the speech model is a fake
whose segments depend on the samples it receives, so the whole path
controller -> worker -> ffmpeg adapter -> model -> transcript file is
exercised without the real model, a video or SSH.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import sys
import types
from array import array
from pathlib import Path
from typing import Any

import numpy
import pytest
from test_split_media import Runner, done, tools

from filetag.core.cli import Cli
from filetag.core.listen import ListenCommand
from filetag.core.settings import Settings
from filetag.split.listen import (Spoken, Window, counts, mean_db, parse_window, pauses,
                                  window_lines)
from filetag.worker import listen as worker_listen
from filetag.worker.cli import WorkerCli
from filetag.worker.errors import WorkerError
from filetag.worker.listen import ListenAction, Transcriber, loudness, whisper_model


def reference_loudness(raw: bytes, step: float = 0.5) -> list[float]:
    """Loudness exactly as ``aicd_listen`` v2 computed it from its WAV file.

    Args:
        raw: Signed 16-bit samples at 16 kHz.
        step: Seconds per value.

    Returns:
        dBFS per step.
    """
    samples = memoryview(raw).cast("h")
    size = int(16000 * step)
    out = []
    for k in range(0, len(samples) - size + 1, size):
        chunk = samples[k:k + size]
        rms = math.sqrt(sum(x * x for x in chunk) / size)
        out.append(20 * math.log10(rms / 32768 + 1e-9))
    return out


def sound(*blocks: tuple[int, float]) -> bytes:
    """Build 16 kHz samples from blocks of (amplitude, seconds) with a fixed pseudo-random wobble.

    Args:
        blocks: Amplitude and length in seconds.

    Returns:
        Signed 16-bit samples.
    """
    rng = numpy.random.default_rng(7)
    parts = [(rng.uniform(-1, 1, int(16000 * seconds)) * amplitude).astype(numpy.int16)
             for amplitude, seconds in blocks]
    return numpy.concatenate(parts).tobytes()


class FakeModel:  # pylint: disable=too-few-public-methods
    """Speech model whose segments depend on the samples.

    Attributes:
        calls: Keyword arguments of every transcription.
    """

    def __init__(self) -> None:
        """Start without calls."""
        self.calls: list[dict[str, Any]] = []

    def transcribe(self, audio: numpy.ndarray, **options: Any) -> tuple[Any, None]:
        """Return one segment per 7 s, named by the mean of the samples.

        Args:
            audio: Samples.
            **options: Options of the call.

        Returns:
            Segments and no information.
        """
        assert audio.dtype == numpy.float32
        self.calls.append(options)
        length = len(audio) / 16000
        mark = f"{float(numpy.abs(audio).mean()):.4f}"
        segments = [types.SimpleNamespace(start=t, end=min(length, t + 6.5), text=f" said {mark} ")
                    for t in numpy.arange(0.25, length - 1, 7.0)]
        return iter(segments), None


class FakeMedia:  # pylint: disable=too-few-public-methods
    """Sound of an invented recording.

    Attributes:
        raw: Samples of the whole recording.
        fail: Raise on the next call.
    """

    def __init__(self, raw: bytes) -> None:
        """Store the samples.

        Args:
            raw: Samples of the whole recording, 16 kHz.
        """
        self.raw = raw
        self.fail = False

    def pcm16(self, video: Path, start: float, end: float) -> bytes:
        """Cut the samples of a stretch.

        Args:
            video: Recording.
            start: First second.
            end: Last second.

        Returns:
            The samples.

        Raises:
            WorkerError: When ``fail`` is set.
        """
        assert video.name == "rec.mp4"
        if self.fail:
            raise WorkerError("the sound from 0 s cannot be read (ffmpeg: moov atom not found)")
        return self.raw[int(start * 16000) * 2:int(end * 16000) * 2]


RECORDING = sound((9000, 20.0), (40, 12.0), (9000, 8.0), (900, 10.0), (9000, 30.0))


def test_window_parsing_and_names() -> None:
    """Windows are H:MM:SS-H:MM:SS; the file name carries both ends and the model."""
    window = parse_window("6:08:00-6:24:00")
    assert window == Window(22080.0, 23040.0)
    assert window.minutes == pytest.approx(16.0)
    assert window.label == "6:08:00-6:24:00"
    assert window.file_name("small") == "listen-6_08_00-6_24_00-small.txt"
    assert window.file_name("org/large v3") == "listen-6_08_00-6_24_00-org_large_v3.txt"
    for wrong in ("6:08:00", "6:08:00-6:24:00-7:00:00", "6:24:00-6:08:00", "x-6:00:00"):
        with pytest.raises(ValueError):
            parse_window(wrong)


def test_loudness_equals_the_prototype() -> None:
    """Every value equals the prototype's, bit for bit; a short rest gives nothing."""
    raw = RECORDING + b"\x10\x00" * 100
    samples = numpy.frombuffer(raw, dtype=numpy.int16)
    assert loudness(samples) == reference_loudness(raw)
    assert loudness(samples[:7999]) == []
    full = array("h", [32767, -32767] * 4000)
    assert loudness(numpy.frombuffer(full.tobytes(), dtype=numpy.int16))[0] == pytest.approx(0.0, abs=0.001)


def test_pauses_keep_the_prototype_behaviour() -> None:
    """Silence 20 dB and quiet 9 dB below speech; a quiet stretch beside a silence stays listed."""
    assert not pauses([], 0.0, 5.0)
    sharp = [0.0] * 10 + [-50.0] * 20 + [0.0] * 10
    assert pauses(sharp, 100.0, 5.0) == [(105.0, 115.0, "silence")]
    soft = [0.0] * 10 + [-12.0] * 4 + [-50.0] * 20 + [-12.0] * 4 + [0.0] * 10
    assert pauses(soft, 0.0, 5.0) == [(5.0, 19.0, "quiet"), (7.0, 17.0, "silence")]
    assert not pauses(soft, 0.0, 30.0)
    assert pauses([0.0] * 10 + [-50.0] * 12, 0.0, 5.0) == [(5.0, 11.0, "silence")]


def test_mean_db_and_window_lines() -> None:
    """Lines are sorted by position, pauses before speech at the same second."""
    values = [-20.0] * 10 + [-60.0] * 20 + [-20.0] * 10
    assert mean_db(values, 0.0, 0.0, 5.0) == pytest.approx(-20.0)
    assert mean_db([], 0.0, 0.0, 5.0) == -99.0
    window = Window(3600.0, 3620.0)
    lines = window_lines(window, values, [Spoken(15.2, 19.0, " three "), Spoken(5.0, 9.0, " two"),
                                          Spoken(0.0, 4.0, "one ")], 5.0)
    assert lines == [
        "=== window 1:00:00 - 1:00:20 (0.3 min) ===",
        "1:00:00  [-20.0 dB] one",
        "1:00:05  pause silence 10 s until 1:00:15",
        "1:00:05  [-60.0 dB] two",
        "1:00:15  [-20.0 dB] three",
    ]
    assert counts(lines) == (3, 1)


def test_pcm16_command_and_failure() -> None:
    """The ffmpeg arguments are those of the prototype; an odd byte is dropped; failures name the cause."""
    runner = Runner(done(b"\x01\x00\x02\x00\x03"))
    assert tools(runner).pcm16(Path("v.mp4"), 3.5, 10.0) == b"\x01\x00\x02\x00"
    assert runner.commands[0] == ["/usr/bin/ffmpeg", "-v", "error", "-ss", "3.50", "-t", "6.50", "-i", "v.mp4",
                                  "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "s16le", "-"]
    for answer in (done(err=b"x\nmoov atom not found\n", code=1), done(b"")):
        with pytest.raises(WorkerError, match="cannot be read"):
            tools(Runner(answer)).pcm16(Path("v.mp4"), 0, 1)


def test_whisper_model_uses_the_prototype_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CPU, int8, all cores, the cache folder as download root; loaded once.

    Args:
        tmp_path: Test folder.
        monkeypatch: Pytest fixture.
    """
    made: list[tuple[str, dict[str, Any]]] = []

    def build(name: str, **options: Any) -> FakeModel:
        """Record the model choice.

        Args:
            name: Model name.
            **options: Keyword arguments.

        Returns:
            A fake model.
        """
        made.append((name, options))
        return FakeModel()

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=build))
    monkeypatch.setattr(worker_listen.os, "cpu_count", lambda: None)
    transcriber = Transcriber("small", "de", tmp_path / "models")
    seen: list[float] = []
    spoken = transcriber.transcribe(numpy.zeros(16000 * 20, dtype=numpy.float32), seen.append)
    transcriber.transcribe(numpy.zeros(16000 * 5, dtype=numpy.float32), seen.append)
    assert made == [("small", {"device": "cpu", "compute_type": "int8", "cpu_threads": 4,
                               "download_root": str(tmp_path / "models")})]
    assert (tmp_path / "models").is_dir()
    assert [s.start for s in spoken] == [0.25, 7.25, 14.25] and seen[:3] == [6.75, 13.75, 20.0]
    assert transcriber.model.calls[0] == {"language": "de", "beam_size": 1, "vad_filter": False,
                                          "condition_on_previous_text": False}
    assert whisper_model is worker_listen.whisper_model


def worker_args(tmp_path: Path, *extra: str) -> argparse.Namespace:
    """Parse a ``filetag-worker listen`` command line.

    Args:
        tmp_path: Test folder.
        *extra: Further arguments.

    Returns:
        The arguments.
    """
    video = tmp_path / "rec.mp4"
    video.write_bytes(b"v")
    return WorkerCli.parser().parse_args(["listen", str(video), "0:00:05-0:01:10", "0:00:30-0:00:45",
                                          "--workdir", str(tmp_path / "work"), "--model-dir",
                                          str(tmp_path / "models"), *extra])


def action(media: FakeMedia, err: io.StringIO, out: io.StringIO) -> ListenAction:
    """Build the action with fakes.

    Args:
        media: Fake sound.
        err: Progress.
        out: JSON answer.

    Returns:
        The action.
    """
    return ListenAction(media, lambda name, root: FakeModel(), err, out)  # type: ignore[arg-type]


def test_listen_action_writes_keeps_and_redoes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One unit per window; a second run keeps the transcripts; --force moves the old ones to geloescht.

    Args:
        tmp_path: Test folder.
        monkeypatch: Pytest fixture.
    """
    monkeypatch.setattr(worker_listen, "PROGRESS_EVERY", 10.0)
    media = FakeMedia(RECORDING)
    err, out = io.StringIO(), io.StringIO()
    assert action(media, err, out).run(worker_args(tmp_path)) == 0
    answer = json.loads(out.getvalue())
    first = tmp_path / "work" / "listen-0_00_05-0_01_10-small.txt"
    assert [item["file"] for item in answer["windows"]] == [
        str(first), str(tmp_path / "work" / "listen-0_00_30-0_00_45-small.txt")]
    assert [item["outcome"] for item in answer["windows"]] == ["done", "done"]
    lines = first.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "=== window 0:00:05 - 0:01:10 (1.1 min) ==="
    assert "0:00:20  pause silence 12 s until 0:00:32" in lines
    assert lines == answer["windows"][0]["lines"]
    text = err.getvalue()
    for part in ("Listening to 2 window(s) of rec.mp4 with faster-whisper small", "Window 1/2",
                 "loading speech model small", "transcribed up to 0:00:", "done: 10 line(s)",
                 "Result: 2 done, 0 kept, 0 failed"):
        assert part in text, part
    err, out = io.StringIO(), io.StringIO()
    assert action(media, err, out).run(worker_args(tmp_path)) == 0
    assert "kept: transcribed before (10 line(s)" in err.getvalue()
    assert json.loads(out.getvalue())["windows"][0]["lines"] == lines
    assert action(media, io.StringIO(), io.StringIO()).run(worker_args(tmp_path, "--force")) == 0
    assert (tmp_path / "work" / "geloescht" / first.name).exists() and first.exists()


def test_listen_action_failures(tmp_path: Path) -> None:
    """A broken window fails as a unit, the others go on; bad input stops before any work.

    Args:
        tmp_path: Test folder.
    """
    media = FakeMedia(RECORDING)
    media.fail = True
    err, out = io.StringIO(), io.StringIO()
    assert action(media, err, out).run(worker_args(tmp_path)) == 1
    assert "failed: the sound from 0 s cannot be read (ffmpeg: moov atom not found)" in err.getvalue()
    assert "Result: 0 done, 0 kept, 2 failed" in err.getvalue() and out.getvalue() == ""
    args = worker_args(tmp_path)
    args.windows = ["0:01:00-0:00:10"]
    err = io.StringIO()
    assert action(media, err, io.StringIO()).run(args) == 1
    assert "ends before it starts" in err.getvalue()
    args = worker_args(tmp_path)
    args.video = tmp_path / "missing.mp4"
    err = io.StringIO()
    assert action(media, err, io.StringIO()).run(args) == 1
    assert "is not a file" in err.getvalue()


def test_worker_cli_dispatches_listen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                      isolated_home: Path) -> None:
    """``filetag-worker listen`` reaches the action; the defaults are the prototype's.

    Args:
        tmp_path: Test folder.
        monkeypatch: Pytest fixture.
        isolated_home: Temporary home of the test.
    """
    seen: list[argparse.Namespace] = []
    with monkeypatch.context() as patch:
        patch.setattr(ListenAction, "run", lambda self, args: seen.append(args) or 3)
        assert WorkerCli().run(["listen", str(tmp_path / "rec.mp4"), "1:00:00-1:10:00"]) == 3
    assert (seen[0].model, seen[0].language, seen[0].pause, seen[0].force) == ("small", "de", 5.0, False)
    args = worker_args(tmp_path)
    args.workdir = None
    args.model_dir = None
    assert action(FakeMedia(RECORDING), io.StringIO(), io.StringIO()).run(args) == 0
    assert (isolated_home / ".local" / "state" / "filetag" / "split" / "rec").is_dir()
    assert (isolated_home / ".cache" / "filetag" / "whisper").is_dir()


class InProcessWorker:  # pylint: disable=too-few-public-methods
    """Transport that runs ``filetag-worker listen`` in this process.

    Attributes:
        host: Host name the controller asked for.
        calls: Arguments of every call.
        media: Fake sound.
    """

    def __init__(self, host: str, worker: str | None = None) -> None:
        """Start without calls.

        Args:
            host: Host name.
            worker: Worker program (unused).
        """
        assert worker is None
        self.host = host
        self.calls: list[list[str]] = []
        self.media = FakeMedia(RECORDING)

    def ask(self, action_name: str, *arguments: str, show_progress: bool = False, data: str | None = None) -> Any:
        """Run the action and decode its answer.

        Args:
            action_name: Worker action.
            *arguments: Its arguments.
            show_progress: Must be True.
            data: Must be None.

        Returns:
            The JSON answer.

        Raises:
            RuntimeError: The worker failed.
        """
        assert show_progress and data is None
        self.calls.append([action_name, *arguments])
        out = io.StringIO()
        if action(self.media, io.StringIO(), out).run(WorkerCli.parser().parse_args([action_name, *arguments])):
            raise RuntimeError("the worker failed: listen")
        return json.loads(out.getvalue())


def test_listen_command_runs_on_the_host_and_writes_out(tmp_path: Path) -> None:
    """Settings give host, model, language and pause; --out joins all windows; an older file is parked.

    Args:
        tmp_path: Test folder.
    """
    settings = tmp_path / "filetag.ini"
    settings.write_text("[analyze]\nhost = gpu\n[listen]\nlanguage = en\npause = 2.5\n", encoding="utf-8")
    workers: list[InProcessWorker] = []

    def transport(host: str, worker: str | None) -> InProcessWorker:
        """Build and remember the fake transport.

        Args:
            host: Host name.
            worker: Worker program.

        Returns:
            The fake transport.
        """
        workers.append(InProcessWorker(host, worker))
        return workers[-1]

    video = tmp_path / "rec.mp4"
    video.write_bytes(b"v")
    target = tmp_path / "out" / "listen.txt"
    target.parent.mkdir()
    target.write_text("old\n", encoding="utf-8")
    argv = ["listen", str(video), "0:00:05-0:01:10", "0:00:30-0:00:45", "--workdir", str(tmp_path / "work"),
            "--out", str(target), "--force"]
    command = ListenCommand(Settings(settings), transport)  # type: ignore[arg-type]
    assert command.run(Cli.parser().parse_args(argv)) == 0
    assert workers[0].host == "gpu"
    assert workers[0].calls[0][-9:] == ["--model", "small", "--language", "en", "--pause", "2.5",
                                        "--workdir", str(tmp_path / "work"), "--force"]
    text = target.read_text(encoding="utf-8").splitlines()
    assert text[0] == "=== window 0:00:05 - 0:01:10 (1.1 min) ==="
    assert "=== window 0:00:30 - 0:00:45 (0.2 min) ===" in text
    assert (tmp_path / "out" / "geloescht" / "listen.txt").read_text(encoding="utf-8") == "old\n"
    argv = ["listen", str(tmp_path / "missing.mp4"), "0:00:05-0:01:10", "--host", "box", "--model", "tiny",
            "--pause", "4"]
    assert command.run(Cli.parser().parse_args(argv)) == 1
    assert workers[1].host == "box"
    assert workers[1].calls[0][3:] == ["--model", "tiny", "--language", "en", "--pause", "4"]
    assert command.run(Cli.parser().parse_args(argv[:3])) == 1


def test_cli_dispatches_listen(monkeypatch: pytest.MonkeyPatch) -> None:
    """``filetag listen`` reaches the command; a malformed window ends with exit 2.

    Args:
        monkeypatch: Pytest fixture.
    """
    monkeypatch.setattr(ListenCommand, "run", lambda self, args: 4)
    assert Cli().run(["listen", "rec.mp4", "1:00:00-1:10:00"]) == 4
    monkeypatch.undo()
    assert Cli().run(["listen", "rec.mp4", "1:10:00-1:00:00", "--host", "local"]) == 2
