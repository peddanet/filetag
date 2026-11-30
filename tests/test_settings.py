"""Settings file, ``filetag config`` and the hints before an analysis."""
from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest

from filetag.core.analyze import AnalysisRequest, AnalysisRun
from filetag.core.cli import Cli
from filetag.core.database import Database
from filetag.core.home import Home
from filetag.core.settings import BY_NAME, KEYS, Settings, template
from filetag.core.transport import WorkerTransport

ROOT = Path(__file__).resolve().parents[1]


def worker(tmp_path: Path, models: str) -> str:
    """Write a fake worker that answers ``models`` and fails every job.

    Args:
        tmp_path: Temporary folder.
        models: JSON text of the model list, or ``FAIL`` for a broken worker.

    Returns:
        Path of the program.
    """
    program = tmp_path / "worker"
    answer = "raise SystemExit(3)" if models == "FAIL" else f"print({models!r})\n    raise SystemExit"
    program.write_text(f"""#!{sys.executable}
import json, sys
if sys.argv[1] == "models":
    {answer}
job = json.loads(sys.stdin.buffer.readline())
sys.stdin.buffer.read(job["size"])
print(json.dumps({{"protocol": 1, "job_id": job["job_id"], "status": "error", "error": "x"}}))
""", encoding="utf-8")
    program.chmod(0o755)
    return str(program)


def test_sample_equals_template_and_every_key_is_in_it() -> None:
    """The sample in examples/ is the shipped template; it names every key with its default."""
    text = template()
    assert (ROOT / "examples" / "config.ini.sample").read_text(encoding="utf-8") == text
    for key in KEYS:
        assert f"\n{key.name} = {key.default}".rstrip() + "\n" in text, key.dotted
    assert Settings(ROOT / "examples" / "config.ini.sample").source["analyze.model"] == "file"


def test_defaults_without_file(tmp_path: Path) -> None:
    """Without a file every value is the built-in default.

    Args:
        tmp_path: Temporary folder.
    """
    settings = Settings(tmp_path / "none.ini")
    assert settings.get("analyze.host") == "local"
    assert settings.get("analyze.model") == "qwen3-vl:8b-instruct"
    assert settings.get("analyze.interval") == 5.0 and settings.get("analyze.think_every") == 6
    assert set(settings.source.values()) == {"default"}


@pytest.mark.parametrize("text, message", [
    ("[analyze]\nhost = local\ncolour = red\n", "unknown setting analyze.colour"),
    ("[other]\nx = 1\n", "unknown setting other.x"),
    ("[analyze]\ninterval = 0\n", "analyze.interval = '0': must be above 0"),
    ("[analyze]\nmax_frames = -1\n", "must be 0 or more"),
    ("[analyze]\nthink_every = some\n", "invalid literal"),
    ("[analyze]\nhost = -oProxyCommand=x\n", "must not be empty or start with '-'"),
    ("host = local\n", "File contains no section headers"),
])
def test_bad_file_names_the_problem(tmp_path: Path, text: str, message: str) -> None:
    """An unknown key or a value that does not fit stops with file and key.

    Args:
        tmp_path: Temporary folder.
        text: Content of the file.
        message: Part of the expected error.
    """
    path = tmp_path / "filetag.ini"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="filetag.ini") as caught:
        Settings(path)
    assert message in str(caught.value)


def test_init_and_set_keep_comments_and_mode(tmp_path: Path) -> None:
    """init writes the template once with mode 600; set changes one line only.

    Args:
        tmp_path: Temporary folder.
    """
    path = tmp_path / "cfg" / "filetag.ini"
    settings = Settings(path)
    assert settings.set("analyze.host", "gpu-box") == "local"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not settings.init()
    text = path.read_text(encoding="utf-8")
    assert text == template().replace("\nhost = local\n", "\nhost = gpu-box\n")
    assert Settings(path).get("analyze.host") == "gpu-box"
    assert Settings(path).set("analyze.host", "other") == "gpu-box"
    with pytest.raises(ValueError, match="unknown setting analyze.nope"):
        settings.set("analyze.nope", "1")
    with pytest.raises(ValueError, match="must be above 0"):
        settings.set("analyze.interval", "-2")


@pytest.mark.parametrize("text, expected", [
    ("[analyze]\nmodel = m\n", "[analyze]\nmodel = m\nhost = h\n"),
    ("[analyze]\nmodel = m\n\n[later]\n", "[analyze]\nmodel = m\n\nhost = h\n[later]\n"),
    ("# only a comment\n", "# only a comment\n\n[analyze]\nhost = h\n"),
])
def test_set_adds_a_missing_key_or_section(tmp_path: Path, text: str, expected: str) -> None:
    """A key missing in its section is added there; a missing section at the end.

    Args:
        tmp_path: Temporary folder.
        text: File before.
        expected: File after.
    """
    path = tmp_path / "filetag.ini"
    path.write_text(text, encoding="utf-8")
    # the parser refuses an unknown section, so the class is given a file it accepts
    settings = Settings(tmp_path / "missing.ini")
    settings.path = path
    settings.set("analyze.host", "h")
    assert path.read_text(encoding="utf-8") == expected


def test_cli_config_show_path_init_set(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The config sub-command shows sources, writes the template and changes a value.

    Args:
        tmp_path: Temporary folder.
        capsys: pytest fixture capturing output.
    """
    home = Home({"FILETAG_HOME": str(tmp_path)})
    cli = Cli(home=home)
    assert cli.run(["config"]) == 0
    out = capsys.readouterr().out
    assert "(not there; built-in defaults" in out and "analyze.model" in out and "default" in out
    assert cli.run(["config", "path"]) == 0 and capsys.readouterr().out.strip() == str(home.settings)
    assert cli.run(["config", "init"]) == 0 and "written:" in capsys.readouterr().out
    assert cli.run(["config", "init"]) == 0 and "exists, left unchanged" in capsys.readouterr().out
    assert cli.run(["config", "set", "analyze.host", "gpu-box"]) == 0
    assert "analyze.host: local -> gpu-box" in capsys.readouterr().out
    assert cli.run(["config"]) == 0
    assert any(line.split()[:3] == ["analyze.host", "gpu-box", "file"]
               for line in capsys.readouterr().out.splitlines())
    assert cli.run(["config", "set", "analyze.host"]) == 2
    assert "needs a key and a value" in capsys.readouterr().err
    assert cli.run(["config", "set", "analyze.x", "1"]) == 2
    assert "unknown setting analyze.x" in capsys.readouterr().err


def test_cli_takes_host_and_model_from_the_settings(tmp_path: Path,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    """analyze and models use the settings file; an option on the command line wins.

    Args:
        tmp_path: Temporary folder.
        capsys: pytest fixture capturing output.
    """
    home = Home({"FILETAG_HOME": str(tmp_path / "home")})
    settings = Settings(home.settings)
    settings.set("analyze.model", "from-file")
    program = worker(tmp_path, '[{"name": "from-file", "size": 2000000000, "id": "a", '
                               '"capabilities": ["vision"]}]')
    video = tmp_path / "v.mp4"
    video.write_bytes(b"123")
    assert Cli(home=home).run(["analyze", str(video), "--worker", program]) == 1
    out = capsys.readouterr().out
    assert "with from-file on this machine" in out and "not installed" not in out
    assert Cli(home=home).run(["analyze", str(video), "--worker", program, "--model", "given"]) == 1
    assert "the model given is not installed on the worker" in capsys.readouterr().out
    assert Cli(home=home).run(["models", "--worker", program]) == 0
    assert "from-file" in capsys.readouterr().out
    with pytest.raises(ValueError, match="must not be empty"):
        settings.set("analyze.host", "-bad")  # refused before it reaches the file


@pytest.mark.parametrize("models, think_every, hint", [
    ('[{"name": "m", "capabilities": ["vision", "thinking"]}]', 0, "m is a thinking model"),
    ('[{"name": "m", "capabilities": ["vision", "thinking"]}]', 1, None),
    ('[{"name": "m", "capabilities": ["vision"]}]', 0, None),
    ('[{"name": "other", "capabilities": ["vision"]}]', 0, "the model m is not installed"),
    ("FAIL", 0, "the worker gives no model list"),
])
def test_preflight_hints(tmp_path: Path, models: str, think_every: int, hint: str | None) -> None:
    """Before the first file the run warns about thinking models, missing models and dead workers.

    Args:
        tmp_path: Temporary folder.
        models: Model list of the fake worker, or ``FAIL``.
        think_every: Option of the run.
        hint: Expected part of the note, or None for no note.
    """
    program = worker(tmp_path, models)
    lines: list[str] = []
    with Database(":memory:") as db:
        run = AnalysisRun(db, WorkerTransport(worker=program), AnalysisRequest("m", think_every=think_every),
                          lambda event: None, lines.append, clock=lambda: "now")
        run.run([])
    notes = [line for line in lines if line.startswith("  ! ")]
    assert (hint in notes[0]) if hint else not notes, notes
    assert all(key in BY_NAME for key in ("analyze.host", "analyze.model"))
