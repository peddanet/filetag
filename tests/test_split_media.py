"""Tests of the media adapters, the cutting and the worker action ``segment``.

No video and no model is needed: ffmpeg is replaced by a fake runner, the
recording by an invented one with two talks and announcement cards.
"""
from __future__ import annotations

import base64
import io
import json
import math
import subprocess
from array import array
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from filetag.split.cutter import cut_pieces, park, previous_bounds
from filetag.split.pieces import Piece
from filetag.worker.cli import WorkerCli
from filetag.worker.errors import WorkerError
from filetag.worker.media import THUMB_SIZE, MediaTools
from filetag.worker.segment import SegmentAction


def done(out: bytes = b"", err: bytes = b"", code: int = 0) -> "subprocess.CompletedProcess[bytes]":
    """Build a finished process.

    Args:
        out: Standard output.
        err: Standard error.
        code: Exit code.

    Returns:
        The process.
    """
    return subprocess.CompletedProcess([], code, out, err)


class Runner:  # pylint: disable=too-few-public-methods
    """Records commands and answers with prepared processes.

    Attributes:
        answers: Processes still to return.
        commands: Commands received.
        make: File created on every call, if given.
    """

    def __init__(self, *answers: "subprocess.CompletedProcess[bytes]", make: Path | None = None) -> None:
        """Store the answers.

        Args:
            answers: Processes to return in order.
            make: File created on every call.
        """
        self.answers = list(answers)
        self.commands: list[list[str]] = []
        self.make = make

    def __call__(self, command: Sequence[str]) -> "subprocess.CompletedProcess[bytes]":
        """Record and answer.

        Args:
            command: The command.

        Returns:
            The next prepared process.
        """
        self.commands.append(list(command))
        if self.make is not None:
            self.make.write_bytes(b"cut")
        return self.answers.pop(0)


def tools(runner: Runner) -> MediaTools:
    """Build MediaTools with a fake runner and programs found everywhere.

    Args:
        runner: Fake runner.

    Returns:
        The tools.
    """
    return MediaTools(runner, lambda name: f"/usr/bin/{name}")


def pcm(*blocks: tuple[int, int]) -> bytes:
    """Build signed 16-bit samples from blocks of (amplitude, count).

    Args:
        blocks: Amplitude and number of samples.

    Returns:
        Bytes in machine order (little-endian on the test machines).
    """
    samples = array("h")
    for amplitude, count in blocks:
        samples.extend([amplitude, -amplitude] * (count // 2))
    return samples.tobytes()


def test_levels_rms_per_step_and_the_command() -> None:
    """Every 0.5 s gives one dBFS value; a trailing half step and an odd byte are dropped."""
    runner = Runner(done(pcm((16384, 4000), (0, 4000), (100, 1000)) + b"\x01"))
    values = tools(runner).levels(Path("v.mp4"), -5, 60)
    assert len(values) == 2
    assert values[0] == pytest.approx(20 * math.log10(0.5), abs=0.01)
    assert values[1] < -150
    command = runner.commands[0]
    assert command[:8] == ["/usr/bin/ffmpeg", "-v", "error", "-ss", "0.00", "-t", "60.00", "-i"]
    assert command[-7:] == ["-ac", "1", "-ar", "8000", "-f", "s16le", "-"]


def test_levels_failure_names_the_cause() -> None:
    """The last line of ffmpeg's error output is part of the message (v24 rule 5)."""
    runner = Runner(done(err=b"first\nmoov atom not found\n", code=1))
    with pytest.raises(WorkerError, match="moov atom not found"):
        tools(runner).levels(Path("v.mp4"), 10, 20)


def test_thumb_and_jpeg() -> None:
    """Thumbnails must have 64 x 36 bytes; a missing frame is an error with its cause."""
    size = THUMB_SIZE[0] * THUMB_SIZE[1]
    runner = Runner(done(b"\x01" * size), done(b"short"), done(b"JPEG"), done(err=b"bad seek", code=1))
    media = tools(runner)
    assert media.thumb(Path("v.mp4"), 3) == b"\x01" * size
    with pytest.raises(WorkerError, match="no thumbnail"):
        media.thumb(Path("v.mp4"), 4)
    assert media.jpeg(Path("v.mp4"), 5, 640) == b"JPEG"
    assert "scale=640:-2" in runner.commands[2]
    with pytest.raises(WorkerError, match="bad seek"):
        media.jpeg(Path("v.mp4"), 6)


def test_cut_copies_with_tags_and_never_overwrites(tmp_path: Path) -> None:
    """Stream copy with metadata; an existing target and a failed run are errors.

    Args:
        tmp_path: Test folder.
    """
    target = tmp_path / "a.mp4"
    runner = Runner(done(), make=target)
    tools(runner).cut(Path("v.mp4"), 1, 2, target, {"title": "T", "album": "E"})
    command = runner.commands[0]
    assert command[command.index("-c"):command.index("-c") + 2] == ["-c", "copy"]
    assert "title=T" in command and "album=E" in command and "-n" in command
    with pytest.raises(WorkerError, match="exists already"):
        tools(Runner()).cut(Path("v.mp4"), 1, 2, target)
    with pytest.raises(WorkerError, match="could not be cut.*disk full"):
        tools(Runner(done(err=b"disk full", code=1))).cut(Path("v.mp4"), 1, 2, tmp_path / "b.mp4")


def test_park_keeps_older_files(tmp_path: Path) -> None:
    """Moving never overwrites: older files become name.~1~, ~2~ (like mv --backup=numbered).

    Args:
        tmp_path: Test folder.
    """
    for content in ("one", "two", "three"):
        (tmp_path / "x.mp4").write_text(content)
        park(tmp_path / "x.mp4")
    old = tmp_path / "geloescht"
    assert (old / "x.mp4").read_text() == "three"
    assert (old / "x.mp4.~1~").read_text() == "one" and (old / "x.mp4.~2~").read_text() == "two"


def write_bounds(piece: Piece, target: Path) -> None:
    """Cut a piece by writing its bounds into the file.

    Args:
        piece: Planned file.
        target: Path to write.
    """
    target.write_text(f"{piece.start:g}-{piece.end:g}")


def test_cut_pieces_keeps_rewrites_and_moves(tmp_path: Path) -> None:
    """Unchanged pieces stay, changed ones are cut again, stale ones go to geloescht.

    Args:
        tmp_path: Test folder.
    """
    seen: list[tuple[int, str]] = []

    def note(number: int, total: int, piece: Piece, outcome: str) -> None:
        """Record one outcome.

        Args:
            number: Piece number.
            total: Number of pieces.
            piece: Piece.
            outcome: What happened.
        """
        assert 1 <= number <= total and piece.name
        seen.append((number, outcome))

    first = [Piece(0, 60, "a.mp4", "A", "", "filler"), Piece(60, 120, "b.mp4", "B", "", "talk")]
    report = cut_pieces(first, tmp_path, write_bounds, note)
    assert report.written == ["a.mp4", "b.mp4"] and seen == [(1, "written"), (2, "written")]
    assert previous_bounds(tmp_path)["b.mp4"] == ("0:01:00", "0:02:00")
    second = [Piece(0, 60, "a.mp4", "A", "", "filler"), Piece(60, 100, "b.mp4", "B", "", "talk"),
              Piece(100, 120, "c.mp4", "C", "", "filler")]
    (tmp_path / "old.mp4").write_text("stale")
    seen.clear()
    report = cut_pieces(second, tmp_path, write_bounds, note)
    assert report.kept == ["a.mp4"] and report.written == ["b.mp4", "c.mp4"]
    assert sorted(report.moved) == ["b.mp4", "old.mp4"]
    assert seen == [(1, "kept"), (2, "rewritten"), (3, "written")]
    assert (tmp_path / "geloescht" / "b.mp4").read_text() == "60-120"
    assert (tmp_path / "b.mp4").read_text() == "60-100"
    assert previous_bounds(tmp_path / "nothing") == {}


# --- an invented recording: two talks, announcement cards, pauses ---------------------------

SIZE = THUMB_SIZE[0] * THUMB_SIZE[1]
CARDS = {(500, 700): "Ada Lovelace", (2700, 2950): "Bea Beta"}
SILENT = [(640, 690), (1700, 1740), (2650, 2690), (4300, 4340)]
TIMETABLE = """start;end;speaker;title;kind
10:10;10:40;Ada Lovelace (Org);Analytical Engines;talk
10:40;10:50;;Break;break
10:50;11:20;Bea Beta (Org);Second Thoughts;talk
"""


def card_at(second: float) -> str | None:
    """Name the card shown at a position.

    Args:
        second: Position.

    Returns:
        The text or None outside a card.
    """
    return next((text for (lo, hi), text in CARDS.items() if lo <= second < hi), None)


class FakeMedia:
    """Duration, thumbnails, frames, loudness and cutting of the invented recording.

    Attributes:
        cuts: Start, end, target and tags of every cut.
    """

    def __init__(self) -> None:
        """Start without cuts."""
        self.cuts: list[tuple[float, float, Path, dict[str, str]]] = []

    def duration(self, video: Path) -> float:
        """Report the length.

        Args:
            video: Recording.

        Returns:
            80 minutes.
        """
        assert video.name == "rec.mp4"
        return 4800.0

    def thumb(self, video: Path, second: float) -> bytes:
        """Cut a thumbnail.

        Args:
            video: Recording.
            second: Position.

        Returns:
            Bright pixels on a card, dark elsewhere.
        """
        del video
        return (b"\x80" if card_at(second) else b"\x10") * SIZE

    def jpeg(self, video: Path, second: float, width: int = 1024) -> bytes:
        """Cut a frame; its content is the second, so the fake model can answer.

        Args:
            video: Recording.
            second: Position.
            width: Width.

        Returns:
            The whole second as text.
        """
        del video, width
        return str(int(second)).encode()

    def levels(self, video: Path, start: float, end: float, step: float = 0.5) -> list[float]:
        """Measure loudness: silent stretches at -80 dBFS, speech at -20.

        Args:
            video: Recording.
            start: First second.
            end: Last second.
            step: Seconds per value.

        Returns:
            The values.
        """
        del video
        count = int((end - start) / step)
        return [-80.0 if any(lo <= start + k * step < hi for lo, hi in SILENT) else -20.0 for k in range(count)]

    def cut(self, video: Path, start: float, end: float, target: Path,
            tags: dict[str, str] | None = None) -> Path:
        """Write the bounds into the target.

        Args:
            video: Recording.
            start: First second.
            end: Last second.
            target: File to write.
            tags: Metadata.

        Returns:
            The target.
        """
        del video
        target.write_text(f"{start}-{end}")
        self.cuts.append((start, end, target, tags or {}))
        return target


class FakeClient:
    """Ollama stand-in for the invented recording.

    Attributes:
        caps: Reported capabilities.
        questions: Number of requests.
    """

    def __init__(self, capabilities: list[str] | None = None) -> None:
        """Choose the capabilities.

        Args:
            capabilities: Reported capabilities; default completion and vision.
        """
        self.caps = ["completion", "vision"] if capabilities is None else capabilities
        self.questions = 0

    def capabilities(self, model: str) -> list[str]:
        """Report the capabilities.

        Args:
            model: Model.

        Returns:
            The capabilities.
        """
        assert model == "vlm"
        return self.caps

    def generate(self, model: str, prompt: str, options: dict[str, int | float],
                 image: str | None = None, think: bool | None = None,
                 schema: dict[str, Any] | None = None) -> dict[str, Any]:
        """Answer from the invented cards.

        Args:
            model: Model.
            prompt: Prompt.
            options: Options.
            image: Base64 frame (the whole second as text).
            think: Thinking switch.
            schema: Schema.

        Returns:
            Class or text of the frame.
        """
        assert model == "vlm" and options["temperature"] == 0 and schema is None
        assert think is (False if "thinking" in self.caps else None)
        self.questions += 1
        text = card_at(int(base64.b64decode(str(image)).decode()))
        if "Classify" in prompt:
            return {"response": "announcement" if text else "stage"}
        return {"response": text or "NONE"}


def segment_args(tmp_path: Path, *extra: str) -> list[str]:
    """Build the command line of the worker action for the invented recording.

    Args:
        tmp_path: Test folder.
        extra: Further arguments.

    Returns:
        The arguments.
    """
    table = tmp_path / "timetable.csv"
    table.write_text(TIMETABLE, encoding="utf-8")
    return ["segment", str(tmp_path / "rec.mp4"), "--timetable", str(table), "--day", "2026-01-01",
            "--stream-start", "2026-01-01 09:00:00", "--model", "vlm", "--workdir", str(tmp_path / "work"),
            "--prefix", "EV", *extra]


def run_segment(tmp_path: Path, media: FakeMedia, client: FakeClient, *extra: str) -> tuple[int, str, str]:
    """Run the action.

    Args:
        tmp_path: Test folder.
        media: Fake media.
        client: Fake client.
        extra: Further arguments.

    Returns:
        Exit code, standard error and standard output.
    """
    err, out = io.StringIO(), io.StringIO()
    args = WorkerCli.parser().parse_args(segment_args(tmp_path, *extra))
    code = SegmentAction(media, client, err, out).run(args)  # type: ignore[arg-type]
    return code, err.getvalue(), out.getvalue()


def test_segment_plans_cuts_and_reuses_the_cache(tmp_path: Path) -> None:
    """Units on stderr, JSON on stdout, files in the work folder; a second run asks nothing.

    Args:
        tmp_path: Test folder.
    """
    media, client = FakeMedia(), FakeClient()
    code, err, out = run_segment(tmp_path, media, client, "--cut", "--event", "Event")
    assert code == 0, err
    assert "Planning 2 talk(s) of rec.mp4 with vlm" in err and "Talk 1/2" in err and "Talk 2/2" in err
    assert "located: card 0:08:21-0:11:39, start 0:11:34" in err
    assert "Piece 1/" in err and "Result: 2 talk(s) located" in err
    plan = json.loads(out)
    pieces = plan["pieces"]
    assert pieces[0]["start"] == 0 and pieces[-1]["end"] == 4800
    assert all(a["end"] == b["start"] for a, b in zip(pieces, pieces[1:]))
    ada = plan["talks"][0]
    assert (int(ada["card_first"]), int(ada["card_last"]), int(ada["talk"])) == (500, 699, 688)
    work = tmp_path / "work"
    assert (work / "plan.csv").read_text().splitlines()[1].startswith("10:10;10:40;")
    assert (work / "pieces.csv").exists() and (work / "frames.json").exists()
    assert len(media.cuts) == len(pieces) and media.cuts[0][3]["album"] == "Event"
    asked = client.questions
    code, err, _ = run_segment(tmp_path, media, client, "--cut")
    assert code == 0 and client.questions == asked and "0 new model question(s)" in err
    assert f"{len(pieces)} kept" in err


def test_segment_with_fixes_and_without_sound(tmp_path: Path) -> None:
    """Hand-set boundaries come from <workdir>/fixes.csv; bad lines are named.

    Args:
        tmp_path: Test folder.
    """
    work = tmp_path / "work"
    work.mkdir()
    (work / "fixes.csv").write_text("10:10;start;0:11:00\n10:10;bogus;1\n", encoding="utf-8")
    code, err, out = run_segment(tmp_path, FakeMedia(), FakeClient(), "--no-sound")
    assert code == 0, err
    assert "1 boundary(ies) set by hand" in err and "ignored line" in err
    assert json.loads(out)["talks"][0]["talk"] == 660


def test_segment_errors_are_reported_as_failed(tmp_path: Path) -> None:
    """Missing vision, missing fixes file and a broken clock end with exit 1 and the cause.

    Args:
        tmp_path: Test folder.
    """
    code, err, _ = run_segment(tmp_path, FakeMedia(), FakeClient(["completion"]))
    assert code == 1 and "cannot read pictures" in err and "FAILED" in err
    code, err, _ = run_segment(tmp_path, FakeMedia(), FakeClient(), "--fixes", str(tmp_path / "none.csv"))
    assert code == 1 and "fixes unreadable" in err
    args = segment_args(tmp_path)
    args[args.index("--day") + 1] = "2026-13-01"
    stream = io.StringIO()
    code = SegmentAction(FakeMedia(), FakeClient(), stream, io.StringIO()).run(  # type: ignore[arg-type]
        WorkerCli.parser().parse_args(args))
    assert code == 1 and "timetable or clock unusable" in stream.getvalue()


def test_segment_imports_prototype_answers_and_thinking_switch(tmp_path: Path) -> None:
    """Prototype answers are taken over; a thinking model gets think=false.

    Args:
        tmp_path: Test folder.
    """
    old = tmp_path / "old"
    old.mkdir()
    (old / "kind.json").write_text(json.dumps({"0": "stage"}), encoding="utf-8")
    (old / "ocr.json").write_text(json.dumps({"0": "NONE"}), encoding="utf-8")
    code, err, _ = run_segment(tmp_path, FakeMedia(), FakeClient(["vision", "thinking"]),
                               "--import-prototype", str(old))
    assert code == 0 and "imported 1 frame text(s) and 1 frame class(es)" in err


def test_worker_cli_dispatches_segment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``filetag-worker segment`` reaches the action with the injected client.

    Args:
        tmp_path: Test folder.
        monkeypatch: Pytest fixture.
    """
    seen: dict[str, object] = {}

    def fake_run(self: SegmentAction, args: object) -> int:
        """Record the client.

        Args:
            self: The action.
            args: Command line.

        Returns:
            7.
        """
        assert args is not None
        seen["client"] = self.client
        return 7

    monkeypatch.setattr(SegmentAction, "run", fake_run)
    client = FakeClient()
    assert WorkerCli(client=client).run(segment_args(tmp_path)) == 7  # type: ignore[arg-type]
    assert seen["client"] is client
