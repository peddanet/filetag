"""Tests of ``filetag split`` (controller), the worker action ``pieces`` and schema 3.

The worker runs in this process: a fake transport hands the command line and
the standard input to the real worker code (``SegmentAction`` with the
invented recording of ``test_split_media``, ``pieces``), so the whole path
controller -> worker -> copy -> database is exercised without SSH, model or
video.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sqlite3
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_split_media import TIMETABLE, FakeClient, FakeMedia

from filetag.core.cli import Cli
from filetag.core.database import SCHEMA, SCHEMA_2, SCHEMA_VERSION, Database
from filetag.core.settings import Settings
from filetag.core.split import SplitCommand
from filetag.core.transport import WorkerTransport
from filetag.worker import pieces
from filetag.worker.cli import WorkerCli
from filetag.worker.errors import WorkerError
from filetag.worker.segment import MARKER, SegmentAction, default_workdir


class InProcessWorker:
    """Transport that runs the worker code in this process.

    Attributes:
        host: Host name the controller asked for.
        media: Fake media of the invented recording.
        client: Fake model.
        calls: Action and arguments of every call.
        damage: True changes every copy on the way (checksum test).
    """

    def __init__(self, host: str, worker: str | None = None) -> None:
        """Start without calls.

        Args:
            host: Host name.
            worker: Worker program (unused).
        """
        assert worker is None
        self.host = host
        self.media = FakeMedia()
        self.client = FakeClient()
        self.calls: list[list[str]] = []
        self.damage = False

    def ask(self, action: str, *arguments: str, show_progress: bool = False, data: str | None = None) -> Any:
        """Run ``segment`` or ``pieces drop`` and decode the answer.

        Args:
            action: Worker action.
            *arguments: Its arguments.
            show_progress: Ignored.
            data: Standard input.

        Returns:
            The JSON answer.

        Raises:
            RuntimeError: The worker failed.
        """
        del show_progress
        self.calls.append([action, *arguments])
        args = WorkerCli.parser().parse_args([action, *arguments])
        if action == "segment":
            out = io.StringIO()
            code = SegmentAction(self.media, self.client, io.StringIO(), out,  # type: ignore[arg-type]
                                 io.StringIO(data or "")).run(args)
            if code != 0:
                raise RuntimeError("the worker failed: segment")
            return json.loads(out.getvalue())
        raw, err = io.BytesIO(), io.StringIO()
        if pieces.run(args, raw, err) != 0:
            raise RuntimeError(err.getvalue().strip())
        return json.loads(raw.getvalue())

    def receive(self, action: str, *arguments: str, write: Callable[[bytes], None]) -> None:
        """Run ``pieces send`` and pass the bytes on.

        Args:
            action: Worker action.
            *arguments: Its arguments.
            write: Receives the data.

        Raises:
            RuntimeError: The worker failed.
        """
        self.calls.append([action, *arguments])
        raw, err = io.BytesIO(), io.StringIO()
        if pieces.run(WorkerCli.parser().parse_args([action, *arguments]), raw, err) != 0:
            raise RuntimeError(err.getvalue().strip())
        data = raw.getvalue()
        write(data + b"!" if self.damage else data)


def split_args(tmp_path: Path, *extra: str) -> argparse.Namespace:
    """Parse a ``filetag split`` command line for the invented recording.

    Args:
        tmp_path: Test folder.
        *extra: Further arguments.

    Returns:
        The parsed arguments.
    """
    table = tmp_path / "timetable.csv"
    table.write_text(TIMETABLE, encoding="utf-8")
    argv = ["split", str(tmp_path / "rec.mp4"), "--timetable", str(table), "--day", "2026-01-01",
            "--stream-start", "2026-01-01 09:00:00", "--model", "vlm", "--prefix", "EV",
            "--workdir", str(tmp_path / "work"), "--db", str(tmp_path / "db.sqlite"), *extra]
    return Cli.parser().parse_args(argv)


def command(tmp_path: Path, worker: InProcessWorker, answers: list[str] | None = None,
            interactive: bool = False) -> SplitCommand:
    """Build the command with the in-process worker.

    Args:
        tmp_path: Test folder.
        worker: The fake transport.
        answers: Answers to questions.
        interactive: True when questions may be asked.

    Returns:
        The command.
    """
    replies = list(answers or [])
    return SplitCommand(Settings(tmp_path / "filetag.ini"), str(tmp_path / "db.sqlite"),
                        lambda question: replies.pop(0), interactive,
                        lambda host, program: worker)  # type: ignore[arg-type,return-value]


def test_split_local_copies_checks_and_empties_the_transfer_folder(tmp_path: Path,
                                                                   capsys: pytest.CaptureFixture[str]) -> None:
    """--store local: cut into the transfer folder, copy with SHA-256, drop on the worker, record.

    Args:
        tmp_path: Test folder.
        capsys: Pytest fixture.
    """
    worker = InProcessWorker("gpu-box")
    local = tmp_path / "local"
    args = split_args(tmp_path, "--host", "gpu-box", "--cut", "--store", "local", "--local-dir", str(local))
    assert command(tmp_path, worker).run(args) == 0
    err = capsys.readouterr().err
    assert "Copying" in err and "SHA-256 equal" in err and "transfer folder on gpu-box emptied" in err
    files = sorted(p.name for p in local.glob("*.mp4"))
    assert files and not (tmp_path / "work" / "transfer").exists()
    segment = worker.calls[0]
    assert segment[0] == "segment" and "--stdin" in segment and "--transfer" in segment
    with Database(str(tmp_path / "db.sqlite")) as db:
        rows = db.segments("gpu-box", str(tmp_path / "rec.mp4"))
    assert sorted(r["name"] for r in rows) == files
    talk = next(r for r in rows if r["kind"] == "talk")
    assert talk["start_source"] == "sound" and talk["slot"] == "10:10" and talk["stored"] == f"local:{local}"
    assert rows[0]["start_source"] == "stream" and rows[-1]["end_source"] == "stream"
    worker.calls.clear()
    assert command(tmp_path, worker).run(args) == 0
    assert "kept: same SHA-256" in capsys.readouterr().err


def test_split_both_keeps_the_worker_files(tmp_path: Path) -> None:
    """--store both: copies checked, the worker keeps its pieces in --worker-dir.

    Args:
        tmp_path: Test folder.
    """
    worker = InProcessWorker("gpu-box")
    keep = tmp_path / "keep"
    args = split_args(tmp_path, "--host", "gpu-box", "--cut", "--store", "both", "--worker-dir", str(keep),
                      "--local-dir", str(tmp_path / "local"))
    assert command(tmp_path, worker).run(args) == 0
    assert "--checksums" in worker.calls[0] and str(keep) in worker.calls[0]
    assert sorted(p.name for p in keep.glob("*.mp4")) == sorted(p.name for p in (tmp_path / "local").glob("*.mp4"))
    with Database(str(tmp_path / "db.sqlite")) as db:
        stored = db.segments("gpu-box", str(tmp_path / "rec.mp4"))[0]["stored"]
    assert stored == f"gpu-box:{keep} local:{tmp_path / 'local'}"


def test_split_asks_where_to_store_and_refuses_without_terminal(tmp_path: Path) -> None:
    """split.store = ask: a terminal is asked (invalid answers repeat), else the run stops.

    Args:
        tmp_path: Test folder.
    """
    worker = InProcessWorker("gpu-box")
    args = split_args(tmp_path, "--host", "gpu-box", "--cut")
    assert command(tmp_path, worker, ["x", "w"], interactive=True).run(args) == 0
    assert "--transfer" not in worker.calls[0] and "--checksums" not in worker.calls[0]
    with pytest.raises(RuntimeError, match="give --store"):
        command(tmp_path, worker).run(args)


def test_split_on_this_machine_plans_only_with_fixes(tmp_path: Path) -> None:
    """Host local: no question; without --cut only the plan is recorded; fixes travel on stdin.

    Args:
        tmp_path: Test folder.
    """
    worker = InProcessWorker("local")
    fixes = tmp_path / "fixes.csv"
    fixes.write_text("10:10;start;0:11:00\n", encoding="utf-8")
    assert command(tmp_path, worker).run(split_args(tmp_path, "--fixes", str(fixes), "--no-sound")) == 0
    assert worker.host == "local" and "--cut" not in worker.calls[0]
    with Database(str(tmp_path / "db.sqlite")) as db:
        rows = db.segments("local", str(tmp_path / "rec.mp4"))
    talk = next(r for r in rows if r["kind"] == "talk")
    assert (talk["start_source"], talk["stored"], talk["note"]) == ("hand", "", "set by hand")


def test_split_stops_on_a_damaged_copy_and_on_a_worker_failure(tmp_path: Path) -> None:
    """A copy with another checksum is removed and the run fails; so does a failing worker.

    Args:
        tmp_path: Test folder.
    """
    worker = InProcessWorker("gpu-box")
    worker.damage = True
    local = tmp_path / "local"
    args = split_args(tmp_path, "--host", "gpu-box", "--cut", "--store", "local", "--local-dir", str(local))
    assert command(tmp_path, worker).run(args) == 1
    assert not list(local.glob("*.part"))
    worker = InProcessWorker("gpu-box")
    worker.client.caps = ["completion"]
    assert command(tmp_path, worker).run(split_args(tmp_path, "--host", "gpu-box")) == 1


def test_split_settings_choose_host_and_model(tmp_path: Path) -> None:
    """split.host/model win; empty values fall back to analyze.host/model.

    Args:
        tmp_path: Test folder.
    """
    seen: list[str] = []
    worker = InProcessWorker("gpu-box")

    def transport(host: str, program: str | None) -> InProcessWorker:
        """Record the host.

        Args:
            host: Host.
            program: Worker program.

        Returns:
            The worker.
        """
        assert program is None
        seen.append(host)
        return worker

    (tmp_path / "filetag.ini").write_text("[analyze]\nhost = gpu-box\nmodel = vlm\n", encoding="utf-8")
    args = split_args(tmp_path)
    args.model = None
    split = SplitCommand(Settings(tmp_path / "filetag.ini"), str(tmp_path / "db.sqlite"), input, False,
                         transport)  # type: ignore[arg-type]
    assert split.run(args) == 0 and seen == ["gpu-box"]
    assert worker.calls[0][worker.calls[0].index("--model") + 1] == "vlm"


def test_cli_dispatches_split(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``filetag split`` reaches the command; its errors end with exit 2.

    Args:
        tmp_path: Test folder.
        monkeypatch: Pytest fixture.
    """
    monkeypatch.setattr(SplitCommand, "run", lambda self, args: 5)
    table = tmp_path / "t.csv"
    table.write_text(TIMETABLE, encoding="utf-8")
    base = ["split", "rec.mp4", "--timetable", str(table), "--day", "2026-01-01", "--stream-start",
            "2026-01-01 09:00:00", "--db", str(tmp_path / "db.sqlite")]
    assert Cli().run(base) == 5
    monkeypatch.undo()
    assert Cli().run([*base[:3], str(tmp_path / "none.csv"), *base[4:]]) == 2


def cut_folder(tmp_path: Path, transfer: bool) -> Path:
    """Build a cut folder with two pieces.

    Args:
        tmp_path: Test folder.
        transfer: True marks it as transfer folder.

    Returns:
        The folder.
    """
    folder = tmp_path / "cut"
    folder.mkdir(parents=True)
    (folder / "pieces.csv").write_text("video_start;video_end;minutes;file\n0:00:00;0:01:00;1.0;a.mp4\n"
                                       "0:01:00;0:02:00;1.0;b.mp4\n", encoding="utf-8")
    (folder / "a.mp4").write_bytes(b"A" * 10)
    (folder / "b.mp4").write_bytes(b"B")
    if transfer:
        (folder / MARKER).write_text("x", encoding="utf-8")
    return folder


def test_pieces_send_only_listed_files(tmp_path: Path) -> None:
    """send writes a listed file; other names, paths and missing lists are refused.

    Args:
        tmp_path: Test folder.
    """
    folder = cut_folder(tmp_path, False)
    out = io.BytesIO()
    pieces.send(folder, "a.mp4", out)
    assert out.getvalue() == b"A" * 10
    for name in ("../a.mp4", "c.mp4"):
        with pytest.raises(WorkerError, match="no piece"):
            pieces.send(folder, name, io.BytesIO())
    with pytest.raises(WorkerError, match="no pieces.csv"):
        pieces.listed(tmp_path)
    (folder / "b.mp4").unlink()
    with pytest.raises(WorkerError, match="cannot be read"):
        pieces.send(folder, "b.mp4", io.BytesIO())
    err = io.StringIO()
    args = WorkerCli.parser().parse_args(["pieces", "send", str(folder), "a.mp4", "b.mp4"])
    assert pieces.run(args, io.BytesIO(), err) == 1 and "exactly one" in err.getvalue()


def test_pieces_drop_only_in_transfer_folders(tmp_path: Path) -> None:
    """drop refuses unmarked folders; it removes the files, then list, marker and folder.

    Args:
        tmp_path: Test folder.
    """
    plain = cut_folder(tmp_path / "x", False)
    with pytest.raises(WorkerError, match="no transfer folder"):
        pieces.drop(plain, ["a.mp4"])
    assert (plain / "a.mp4").exists()
    folder = cut_folder(tmp_path / "y", True)
    assert pieces.drop(folder, ["a.mp4"]) == ["a.mp4"] and folder.exists()
    out = io.BytesIO()
    assert pieces.run(WorkerCli.parser().parse_args(["pieces", "drop", str(folder), "b.mp4", "a.mp4"]), out) == 0
    assert json.loads(out.getvalue()) == {"dropped": ["b.mp4"]} and not folder.exists()


def test_segment_stdin_errors_and_default_workdir(tmp_path: Path, isolated_home: Path) -> None:
    """--stdin needs a timetable; without --timetable or --stdin the run fails; the default work folder is XDG.

    Args:
        tmp_path: Test folder.
        isolated_home: Home of the test.
    """
    assert default_workdir(Path("/v/My Talk!.mp4")) == isolated_home / ".local/state/filetag/split/My_Talk"
    base = ["segment", str(tmp_path / "rec.mp4"), "--day", "2026-01-01", "--stream-start",
            "2026-01-01 09:00:00", "--model", "vlm"]
    for extra, stdin, message in ((["--stdin"], "{}", "holds no timetable"), ([], "", "give --timetable")):
        err = io.StringIO()
        media, client = FakeMedia(), FakeClient()
        action = SegmentAction(media, client, err, io.StringIO(), io.StringIO(stdin))  # type: ignore[arg-type]
        code = action.run(WorkerCli.parser().parse_args([*base, *extra]))
        assert code == 1 and message in err.getvalue()
    assert (isolated_home / ".local/state/filetag/split/rec").is_dir()


def fake_program(tmp_path: Path, body: str) -> str:
    """Write an executable shell script.

    Args:
        tmp_path: Test folder.
        body: Script lines.

    Returns:
        Its path.
    """
    path = tmp_path / "worker.sh"
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def test_transport_receive_and_ask_with_input(tmp_path: Path) -> None:
    """receive streams binary output; ask passes standard input; failures carry the error text.

    Args:
        tmp_path: Test folder.
    """
    program = fake_program(tmp_path, 'if [ "$1" = pieces ]; then printf "\\001\\002"; '
                                     'elif [ "$1" = fail ]; then echo broken >&2; exit 3; else cat; fi')
    transport = WorkerTransport(worker=program)
    got: list[bytes] = []
    transport.receive("pieces", "send", "dir", "a.mp4", write=got.append)
    assert b"".join(got) == b"\x01\x02"
    assert transport.ask("segment", data='{"a": 1}') == {"a": 1}
    with pytest.raises(RuntimeError, match="broken"):
        transport.receive("fail", write=got.append)
    silent = WorkerTransport(worker=fake_program(tmp_path, "exit 4"))
    with pytest.raises(RuntimeError, match="the worker failed: pieces"):
        silent.receive("pieces", write=got.append)


def test_schema_3_migrates_from_2(tmp_path: Path) -> None:
    """A database of schema 2 gets the table segments; an unknown recording has no segments.

    Args:
        tmp_path: Test folder.
    """
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA + SCHEMA_2 + "PRAGMA user_version = 2;")
    conn.close()
    with Database(str(path)) as db:
        assert db.version() == SCHEMA_VERSION == 3
        assert db.segments("h", "v") == []
    assert os.path.getsize(path) > 0
