"""Model commands: worker ps/show/pull/rm, filetag models ..., benchmark and GPU note."""
from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from filetag.core.analyze import AnalysisRequest
from filetag.core.bench import Bench, Score, describe, gpu_note, gpu_share
from filetag.core.cli import Cli
from filetag.core.home import Home
from filetag.core.transport import WorkerTransport
from filetag.worker.cli import PullProgress, WorkerCli
from filetag.worker.errors import WorkerError
from filetag.worker.ollama import OllamaClient


class Ollama(BaseHTTPRequestHandler):
    """HTTP stand-in for the model management of Ollama."""

    def log_message(self, *args: Any) -> None:  # pylint: disable=arguments-differ
        """Keep the test output quiet.

        Args:
            *args: Ignored.
        """

    def send(self, body: bytes, code: int = 200) -> None:
        """Send a body.

        Args:
            body: Bytes to send.
            code: HTTP status.
        """
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self) -> dict[str, Any]:
        """Read the JSON body.

        Returns:
            The decoded body.
        """
        data: dict[str, Any] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        return data

    def do_GET(self) -> None:  # pylint: disable=invalid-name
        """Answer /api/ps."""
        self.send(json.dumps({"models": [
            {"name": "full", "size": 100, "size_vram": 100},
            {"name": "half", "size": 200, "size_vram": 90},
            {"name": "odd", "size": 0, "size_vram": 0}]}).encode())

    def do_POST(self) -> None:  # pylint: disable=invalid-name
        """Answer /api/show and the streamed /api/pull."""
        data = self.body()
        if self.path not in ("/api/show", "/api/pull"):
            self.send(b'{"error": "not found"}', 404)
        elif self.path == "/api/show":
            self.send(json.dumps({"capabilities": ["vision", "thinking"],
                                  "details": {"family": "qwen3vl", "parameter_size": "8.8B"},
                                  "model_info": {"qwen3vl.context_length": 262144}}).encode())
        elif data["model"] == "broken":
            self.send(b'{"status": "pulling manifest"}\n{"error": "file does not exist"}\n')
        else:
            lines = [{"status": "pulling manifest"}, {"status": "pulling abc", "total": 100, "completed": 5},
                     {"status": "pulling abc", "total": 100, "completed": 7},
                     {"status": "pulling abc", "total": 100, "completed": 100}, {"status": "success"}]
            self.send(b"\n".join(json.dumps(line).encode() for line in lines) + b"\n\n")

    def do_DELETE(self) -> None:  # pylint: disable=invalid-name
        """Answer /api/delete: empty body, 404 for an unknown model."""
        if self.body()["model"] == "missing":
            self.send(b'{"error": "model not found"}', 404)
        else:
            self.send(b"")


@pytest.fixture(name="ollama")
def fixture_ollama() -> Iterator[str]:
    """Run the HTTP stand-in.

    Yields:
        Its address.
    """
    stand_in = HTTPServer(("127.0.0.1", 0), Ollama)
    serving = threading.Thread(target=stand_in.serve_forever, daemon=True)
    serving.start()
    try:
        yield "http://127.0.0.1:%d" % stand_in.server_address[1]  # pylint: disable=consider-using-f-string
    finally:
        stand_in.shutdown()
        serving.join()
        stand_in.server_close()


def test_client_manages_models(ollama: str) -> None:
    """ps computes the GPU share, show the facts, pull streams, delete accepts an empty answer.

    Args:
        ollama: Address of the stand-in.
    """
    client = OllamaClient(ollama)
    assert [m["gpu_percent"] for m in client.running()] == [100, 45, 0]
    shown = client.show("m")
    assert shown["context_length"] == 262144 and shown["details"]["parameter_size"] == "8.8B"
    lines: list[dict[str, Any]] = []
    client.pull("m", lines.append)
    assert lines[-1] == {"status": "success"} and len(lines) == 5
    with pytest.raises(WorkerError, match="file does not exist"):
        client.pull("broken", lines.append)
    client.delete("m")
    with pytest.raises(WorkerError, match="404"):
        client.delete("missing")
    with pytest.raises(WorkerError, match="not usable"):
        OllamaClient("http://127.0.0.1:9", timeout=1).pull("m", lines.append)
    with pytest.raises(WorkerError, match="404"):
        OllamaClient(ollama + "/nothing").stream("/api/x", {}, lines.append)


def test_worker_cli_actions(ollama: str, capsys: pytest.CaptureFixture[str]) -> None:
    """The worker answers ps, show, pull and rm with JSON; progress goes to standard error.

    Args:
        ollama: Address of the stand-in.
        capsys: pytest fixture capturing output.
    """
    cli = WorkerCli(client=OllamaClient(ollama))
    assert cli.run(["ps"]) == 0 and json.loads(capsys.readouterr().out)[1]["name"] == "half"
    assert cli.run(["show", "m"]) == 0 and "thinking" in json.loads(capsys.readouterr().out)["capabilities"]
    assert cli.run(["pull", "m"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"model": "m", "status": "success"}
    assert "  5 %" in captured.err and " 100 %" in captured.err and captured.err.count("  7 %") == 0
    assert cli.run(["rm", "m"]) == 0 and json.loads(capsys.readouterr().out)["status"] == "removed"
    assert cli.run(["rm", "missing"]) == 1 and "404" in capsys.readouterr().err


def test_pull_progress_prints_steps_of_ten_percent(capsys: pytest.CaptureFixture[str]) -> None:
    """One line per status and per tenth; lines without size show the status alone.

    Args:
        capsys: pytest fixture capturing output.
    """
    progress = PullProgress()
    for line in ({"status": "verifying"}, {"status": "verifying"},
                 {"status": "p", "total": 2**31, "completed": 2**30}):
        progress(line)
    assert capsys.readouterr().err.splitlines() == ["  verifying", f"  {'p':<40}  50 %    1.0 of 2.0 GiB"]


def test_transport_quotes_remote_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model name reaches the remote shell as one quoted word.

    Args:
        monkeypatch: pytest fixture.
    """
    monkeypatch.setattr("filetag.core.transport.shutil.which", lambda name: f"/usr/bin/{name}")
    remote = WorkerTransport("gpu-box").command("show", "qwen3-vl:8b; rm -rf ~")[-1]
    assert remote == "~/.local/bin/filetag-worker show 'qwen3-vl:8b; rm -rf ~'"


def fake_worker(tmp_path: Path, frames: int = 2, leak: int = 0, share: int = 100) -> str:
    """Write a local fake worker for the controller commands.

    Args:
        tmp_path: Temporary folder.
        frames: Frames reported per job.
        leak: Frames with thinking although it was off.
        share: GPU share reported by ps.

    Returns:
        Path of the program.
    """
    program = tmp_path / "worker"
    program.write_text(f"""#!{sys.executable}
import json, sys
action = sys.argv[1]
if action == "models":
    print(json.dumps([{{"name": "m", "size": 1000000000, "id": "x", "capabilities": ["vision"]}}]))
elif action == "ps":
    print(json.dumps([{{"name": "m", "size": 10, "size_vram": 9, "gpu_percent": {share}}}]))
elif action == "show":
    print(json.dumps({{"name": sys.argv[2], "capabilities": ["completion"], "details": {{}}}}))
elif action == "pull":
    print("  pulling 100 %", file=sys.stderr)
    print(json.dumps({{"status": "success"}}))
elif action == "rm":
    if sys.argv[2] == "missing":
        print("filetag-worker: Ollama answered 404", file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps({{"status": "removed"}}))
elif action == "job":
    job = json.loads(sys.stdin.buffer.readline())
    sys.stdin.buffer.read(job["size"])
    if job["options"]["model"] == "bad":
        print(json.dumps({{"protocol": 1, "job_id": job["job_id"], "status": "error", "error": "nope"}}))
        raise SystemExit
    print(json.dumps({{"protocol": 1, "job_id": job["job_id"], "status": "ok", "model": "ollama/m",
                      "title": "Walk", "story": "s", "tags": [], "watermarks": [],
                      "stats": {{"frames": {frames}, "leak": {leak}}},
                      "captions": [{{"index": 0, "time_s": 1.0, "thinking": False, "text": "t",
                                    "watermarks": []}}]}}))
""", encoding="utf-8")
    program.chmod(0o755)
    return str(program)


def test_cli_models_actions(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """list, ps, show, pull and rm work through the worker; rm asks first.

    Args:
        tmp_path: Temporary folder.
        capsys: pytest fixture capturing output.
    """
    worker = fake_worker(tmp_path, share=60)
    cli = Cli(home=Home({"FILETAG_HOME": str(tmp_path / "home")}))
    base = ["--worker", worker]
    assert cli.run(["models", *base]) == 0 and capsys.readouterr().out.startswith("m ")
    assert cli.run(["models", "ps", *base]) == 0
    out = capsys.readouterr().out
    assert " 60 % GPU" in out and "OLLAMA_IGPU_ENABLE=1" in out
    assert cli.run(["models", "show", "x", *base]) == 0
    assert "cannot read images" in capsys.readouterr().out
    assert cli.run(["models", "pull", "x", *base]) == 0
    captured = capsys.readouterr()
    assert "downloaded: x" in captured.out
    cli.ask = lambda question: "n"
    assert cli.run(["models", "rm", "x", *base]) == 1 and "not removed: x" in capsys.readouterr().out
    cli.ask = lambda question: "y"
    assert cli.run(["models", "rm", "x", *base]) == 0 and "removed: x" in capsys.readouterr().out
    assert cli.run(["models", "rm", "missing", "-y", *base]) == 2
    assert "404" in capsys.readouterr().err
    assert cli.run(["models", "show", *base]) == 2 and "needs a model name" in capsys.readouterr().err
    assert cli.run(["models", "bench", *base]) == 2 and "needs video files" in capsys.readouterr().err


def test_cli_models_ps_without_loaded_models(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """ps says so when no model is loaded, and gives no note at 100 %.

    Args:
        tmp_path: Temporary folder.
        capsys: pytest fixture capturing output.
    """
    program = tmp_path / "w"
    program.write_text(f"#!{sys.executable}\nprint('[]')\n", encoding="utf-8")
    program.chmod(0o755)
    cli = Cli(home=Home({"FILETAG_HOME": str(tmp_path / "home")}))
    assert cli.run(["models", "ps", "--worker", str(program)]) == 0
    assert capsys.readouterr().out == "no model loaded\n"
    worker = fake_worker(tmp_path, share=100)
    assert cli.run(["models", "ps", "--worker", worker]) == 0
    assert "OLLAMA_IGPU_ENABLE" not in capsys.readouterr().out


def test_bench_compares_models(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Every model runs over the same files; failures, leak and GPU share appear in the result.

    Args:
        tmp_path: Temporary folder.
        capsys: pytest fixture capturing output.
    """
    files = []
    for name in ("a.mp4", "b.mp4"):
        (tmp_path / name).write_bytes(name.encode())
        files.append(str(tmp_path / name))
    worker = fake_worker(tmp_path, frames=6, leak=5, share=40)
    cli = Cli(home=Home({"FILETAG_HOME": str(tmp_path / "home")}))
    code = cli.run(["models", "bench", *files, "--worker", worker, "--model", "m", "--model", "bad"])
    out = capsys.readouterr().out
    assert code == 1
    assert "Benchmark m on this machine: 2 file(s), max 6 frames, thinking every 0" in out
    assert "done: 1 of 6 frames, thought on 5: Walk" in out and "failed: nope" in out
    assert "m ran 60 % on the CPU (40 % in GPU memory)" in out
    rows = [line for line in out.splitlines() if line.startswith("  m ") or line.startswith("  bad ")]
    assert rows[0].split()[-6:] == ["2", "of", "12", "10", "40", "%"] and rows[1].endswith("2 failed")
    assert "Result  FAILED  2 model(s), 2 file(s)" in out
    assert cli.run(["models", "bench", str(tmp_path / "none.mp4"), "--worker", worker]) == 2
    assert "not a non-empty file" in capsys.readouterr().err


def test_bench_all_good_and_helpers(tmp_path: Path) -> None:
    """A clean run returns 0; the helpers handle unknown shares and missing models.

    Args:
        tmp_path: Temporary folder.
    """
    (tmp_path / "a.mp4").write_bytes(b"1")
    lines: list[str] = []
    transport = WorkerTransport(worker=fake_worker(tmp_path))
    ticks = iter(range(100))
    bench = Bench(transport, lambda event: None, lines.append, clock=lambda: float(next(ticks)))
    assert bench.run([str(tmp_path / "a.mp4")], [AnalysisRequest("m", max_frames=6, think_every=0)]) == 0
    assert any("Result  DONE" in line for line in lines)
    assert not any("OLLAMA_IGPU_ENABLE" in line for line in lines)
    assert gpu_share(transport, "other") is None
    assert gpu_share(WorkerTransport(worker=str(tmp_path / "none")), "m") is None
    assert gpu_note("m", None) is None and gpu_note("m", 100) is None
    assert Score("x").row("h").split()[:4] == ["x", "h", "0:00", "-"]
    assert describe({"name": "t", "capabilities": ["vision", "thinking"], "context_length": 8})[-1].startswith(
        "note:          a thinking model")
    with pytest.raises(RuntimeError, match="no valid answer"):
        WorkerTransport(worker="/bin/echo").ask("ps")
