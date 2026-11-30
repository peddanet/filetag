"""Tests of the update path: self-restart, run control, CLI and the update script."""
from __future__ import annotations

import json
import os
import runpy
import stat
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest

from filetag import __version__
from filetag.core import runcontrol
from filetag.core.cli import Cli
from filetag.core.runcontrol import RunControl, request_reload, running_jobs
from filetag.core.selfrestart import SelfRestart

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "src" / "filetag" / "data" / "apply-release.sh"
TIMEOUT = 300
GIT_ENV = {"GIT_AUTHOR_NAME": "dev", "GIT_AUTHOR_EMAIL": "1+dev@users.noreply.github.com",
           "GIT_COMMITTER_NAME": "dev", "GIT_COMMITTER_EMAIL": "1+dev@users.noreply.github.com",
           "GIT_CONFIG_NOSYSTEM": "1"}


def executable(path: Path, text: str) -> Path:
    """Write an executable script.

    Args:
        path: Target file.
        text: Content.

    Returns:
        The path.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class FakeRestart:
    """Stands in for :class:`SelfRestart`.

    Attributes:
        answer: Version reported by the "installed release".
        last_error: Reason of a failed probe.
        executed: Number of calls of :meth:`execute`.
    """

    def __init__(self, answer: str | None) -> None:
        """Remember the answer.

        Args:
            answer: Version to report, or None for "does not start".
        """
        self.answer = answer
        self.last_error = "" if answer else "exit code 1: broken"
        self.executed = 0

    def installed_version(self) -> str | None:
        """Report the version.

        Returns:
            The configured answer.
        """
        return self.answer

    def execute(self) -> None:
        """Count the switch instead of replacing the test process."""
        self.executed += 1


# --- self-restart (adapted template tests of the bundle) -------------------------

def test_restart_command_keeps_the_arguments() -> None:
    """The new process runs ``python -m filetag`` with the same arguments."""
    restart = SelfRestart(["analyze", "/data", "--model", "m"], python="/venv/bin/python")
    assert restart.command() == ["/venv/bin/python", "-m", "filetag", "analyze", "/data",
                                 "--model", "m"]
    assert SelfRestart([]).python == sys.executable


def test_restart_probes_the_installed_release(tmp_path: Path) -> None:
    """A release printing 'filetag X.Y.Z' reports X.Y.Z; anything else means 'do not switch'.

    Args:
        tmp_path: Temporary folder.
    """
    good = executable(tmp_path / "good", "#!/bin/sh\necho 'filetag 1.3.0'\n")
    assert SelfRestart([], python=str(good)).installed_version() == "1.3.0"
    bad = SelfRestart([], python=str(executable(tmp_path / "bad", "#!/bin/sh\necho x\nexit 1\n")))
    assert bad.installed_version() is None and "exit code 1" in bad.last_error
    gone = SelfRestart([], python=str(tmp_path / "gone"))
    assert gone.installed_version() is None and "gone" in gone.last_error
    with pytest.raises(OSError):
        gone.execute()


def test_python_dash_m_filetag_reports_the_version(capsys: pytest.CaptureFixture[str],
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """``python -m filetag --version`` is what the live update probes.

    Args:
        capsys: pytest fixture.
        monkeypatch: pytest fixture.
    """
    out = subprocess.run([sys.executable, "-m", "filetag", "--version"], capture_output=True,
                         text=True, check=True, timeout=TIMEOUT).stdout
    assert out.strip() == f"filetag {__version__}"
    monkeypatch.setattr(sys, "argv", ["filetag", "--version"])
    with pytest.raises(SystemExit):
        runpy.run_module("filetag", run_name="__main__")
    assert capsys.readouterr().out.strip() == f"filetag {__version__}"


# --- run control ----------------------------------------------------------------

def test_switch_only_on_request_and_with_another_release(tmp_path: Path) -> None:
    """No request: no probe; same or broken release: kept with an answer; newer: switch.

    Args:
        tmp_path: Temporary folder.
    """
    for answer, expected, text in ((None, False, "kept: installed release does not answer"),
                                   ("0.2.0", False, "kept: installed release is the running one"),
                                   ("0.3.0", True, "switched 0.2.0 -> 0.3.0")):
        control = RunControl(tmp_path, "analyze", ["analyze", "x"],
                             FakeRestart(answer), pid=4242, running="0.2.0")  # type: ignore[arg-type]
        control.register()
        assert json.loads((tmp_path / "jobs" / "4242.job").read_text())["argv"] == ["analyze", "x"]
        assert not control.switch_wanted()
        (tmp_path / "jobs" / "4242.restart").write_text("reload\n")
        assert control.switch_wanted() is expected
        assert (tmp_path / "jobs" / "4242.answer").read_text().startswith(text)
        assert not (tmp_path / "jobs" / "4242.restart").exists()
        control.unregister()
        assert not (tmp_path / "jobs" / "4242.job").exists()
    restart = FakeRestart("1.0.0")
    RunControl(tmp_path, "analyze", [], restart).switch()  # type: ignore[arg-type]
    assert restart.executed == 1


def test_reload_asks_live_jobs_and_drops_dead_ones(tmp_path: Path) -> None:
    """Requests go to running jobs only; answers are collected until the time is up.

    Args:
        tmp_path: Temporary folder.
    """
    assert not request_reload(tmp_path)
    live = RunControl(tmp_path, "analyze", [], FakeRestart("9"), pid=os.getpid())  # type: ignore[arg-type]
    live.register()
    RunControl(tmp_path, "analyze", [], FakeRestart("9"), pid=2 ** 22 + 7).register()  # type: ignore[arg-type]
    (tmp_path / "jobs" / "broken.job").write_text("{", encoding="utf-8")
    ticks = iter(range(100))
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 2:
            live.switch_wanted()          # the job answers while reload waits

    answers = request_reload(tmp_path, wait=10, poll=1, sleep=sleep, clock=lambda: next(ticks))
    assert [(job.pid, text) for job, text in answers] == [(os.getpid(), f"switched {__version__} -> 9")]
    assert not (tmp_path / "jobs" / f"{2 ** 22 + 7}.job").exists()
    assert [job.pid for job in running_jobs(tmp_path)] == [os.getpid()]
    assert request_reload(tmp_path)[0][1] == "requested"


def test_alive_handles_foreign_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A process of another user counts as running.

    Args:
        monkeypatch: pytest fixture.
    """
    def denied(pid: int, sig: int) -> None:
        raise PermissionError(pid, sig)

    monkeypatch.setattr(os, "kill", denied)
    assert runcontrol._alive(1)  # pylint: disable=protected-access


# --- command line -----------------------------------------------------------------

GOOD_WORKER = """#!{python}
import json, sys
if sys.argv[1] == "job":
    job = json.loads(sys.stdin.buffer.readline())
    sys.stdin.buffer.read(job["size"])
    print(json.dumps({{"protocol": 1, "job_id": job["job_id"], "status": "ok", "model": "ollama/m",
                      "title": "Walk", "story": "Story", "tags": [], "watermarks": [],
                      "stats": {{}}, "captions": []}}))
"""


def test_analyze_switches_after_the_first_file(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """A requested reload ends the run after a stored file and starts the new release.

    Args:
        tmp_path: Temporary folder.
        capsys: pytest fixture.
        monkeypatch: pytest fixture.
    """
    monkeypatch.setenv("FILETAG_HOME", str(tmp_path / "home"))
    archive = tmp_path / "archive"
    archive.mkdir()
    for name in ("a.mp4", "b.mp4"):
        (archive / name).write_bytes(name.encode())
    worker = executable(tmp_path / "worker", GOOD_WORKER.format(python=sys.executable))
    jobs = tmp_path / "home" / "jobs"
    jobs.mkdir(parents=True)
    (jobs / f"{os.getpid()}.restart").write_text("reload\n")
    restart = FakeRestart("99.0.0")
    args = ["analyze", str(archive), "--worker", str(worker), "--model", "m"]
    assert Cli(restart=restart).run(args) == 0  # type: ignore[arg-type]
    captured = capsys.readouterr()
    assert captured.out.count("✔ PASS  done: ") == 1 and "switching" in captured.err
    assert restart.executed == 1
    assert (jobs / f"{os.getpid()}.answer").read_text().startswith("switched")
    assert not (jobs / f"{os.getpid()}.job").exists()
    restart = FakeRestart("99.0.0")
    assert Cli(restart=restart).run(args) == 0  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert "already analysed" in out and out.count("✔ PASS  done: ") == 1 and restart.executed == 0


def test_cli_update_passes_options_and_reload_reports(tmp_path: Path,
                                                      capsys: pytest.CaptureFixture[str],
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """``update`` runs the shipped script with the given options; ``reload`` lists jobs.

    Args:
        tmp_path: Temporary folder.
        capsys: pytest fixture.
        monkeypatch: pytest fixture.
    """
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def runner(cmd: list[str], **kwargs: Any) -> int:
        """Record the call instead of running the script.

        Args:
            cmd: Command line.
            **kwargs: Options of the call.

        Returns:
            A fixed exit code.
        """
        calls.append((cmd, kwargs))
        return 3

    cli = Cli(runner=runner)
    assert cli.run(["update", "--list", "-y", "--release-only", "--host", "gpu", "--host", "two",
                    "--downloads", "/dl", "--repo", "/repo", "--resume"]) == 3
    cmd, kwargs = calls[0]
    assert cmd[0] == "bash" and Path(cmd[1]).name == "apply-release.sh"
    assert cmd[2:] == ["--list", "--yes", "--release-only", "--resume", "--host", "gpu",
                       "--host", "two", "--downloads", "/dl", "--repo", "/repo"]
    assert kwargs["env"]["FILETAG_VERSION"] == __version__
    assert kwargs["env"]["FILETAG_VENV"] == sys.prefix
    assert Cli(runner=runner).run(["update", "--abandon"]) == 3 and calls[1][0][2:] == ["--abandon"]
    monkeypatch.setenv("FILETAG_HOME", str(tmp_path))
    assert Cli().run(["reload"]) == 0 and "no running job" in capsys.readouterr().out
    RunControl(tmp_path, "analyze", [], FakeRestart("1"), pid=os.getpid()).register()  # type: ignore[arg-type]
    assert Cli().run(["reload"]) == 0
    assert f"job {os.getpid()} (analyze" in capsys.readouterr().out


# --- the update script -------------------------------------------------------------

def git(cwd: Path, *args: str) -> str:
    """Run git with a fixed identity.

    Args:
        cwd: Working folder.
        *args: git arguments.

    Returns:
        Standard output, stripped.
    """
    env = dict(os.environ, **GIT_ENV)
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True, env=env, timeout=TIMEOUT).stdout.strip()


def script(home: Path, *args: str, input_text: str | None = None,
           **env: str) -> subprocess.CompletedProcess[str]:
    """Run the update script with a fake home.

    Args:
        home: Home folder of the test.
        *args: Script options.
        input_text: Answers on standard input; None for no input.
        **env: Extra environment.

    Returns:
        The finished process.
    """
    full = dict(os.environ, HOME=str(home), NO_COLOR="1", APPLY_RELEASE_ALLOW_ROOT="1",
                XDG_STATE_HOME=str(home / ".local" / "state"),
                XDG_DATA_HOME=str(home / ".local" / "share"), **GIT_ENV, **env)
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, input=input_text,
                          env=full, timeout=TIMEOUT, check=False)


@pytest.fixture(name="project")
def fixture_project(tmp_path: Path) -> dict[str, Path]:
    """An origin with main and develop, a clone with fake tools, a fake installed program.

    Args:
        tmp_path: Temporary folder.

    Returns:
        Paths: home, origin, repo, log.
    """
    home = tmp_path / "home"
    log = tmp_path / "calls.log"
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    executable(seed / "src" / "filetag" / "__init__.py", '__version__ = "0.1.0"\n')
    executable(seed / "install.sh", f'#!/bin/sh\necho "install $1" >> {log}\n'
               f'mkdir -p "$HOME/.local/bin"\nv="${{1#v}}"\n'
               f'printf \'#!/bin/sh\\nif [ "$1" = reload ]; then echo reload >> {log}; '
               f'else echo "filetag %s"; fi\\n\' "$v" > "$HOME/.local/bin/filetag"\n'
               'chmod +x "$HOME/.local/bin/filetag"\n')
    executable(seed / "tools" / "release.sh", f'#!/bin/sh\necho "release.sh $*" >> {log}\n')
    (seed / ".gitignore").write_text("", encoding="utf-8")
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "base")
    git(seed, "tag", "-a", "v0.2.0", "-m", "filetag 0.2.0")
    git(seed, "branch", "develop")
    origin = tmp_path / "origin.git"
    git(tmp_path, "clone", "-q", "--bare", str(seed), str(origin))
    repo = tmp_path / "repo"
    git(tmp_path, "clone", "-q", str(origin), str(repo))
    git(repo, "branch", "develop", "origin/develop")
    executable(home / ".local" / "bin" / "filetag",
               f'#!/bin/sh\nif [ "$1" = reload ]; then echo reload >> {log}; '
               'else echo "filetag 0.1.0"; fi\n')
    return {"home": home, "origin": origin, "repo": repo, "log": log, "tmp": tmp_path}


def test_script_lists_without_repository(tmp_path: Path) -> None:
    """An unreachable repository skips step 1; no archives, nothing changes.

    Args:
        tmp_path: Temporary folder.
    """
    (tmp_path / "dl").mkdir()
    res = script(tmp_path, "--list", "--downloads", str(tmp_path / "dl"), "--repo",
                 str(tmp_path / "none"), "--host", "gpu", FILETAG_REPO=str(tmp_path / "none.git"))
    assert res.returncode == 0, res.stdout + res.stderr
    assert "repository not reachable" in res.stdout and "patch archives:    none" in res.stdout
    assert "worker host:       gpu" in res.stdout
    assert script(tmp_path, "--bogus").returncode == 2


def test_script_installs_newer_release_and_reloads(project: dict[str, Path]) -> None:
    """Step 1 installs the newest tag with install.sh of the clone and asks jobs to switch.

    Args:
        project: Fixture.
    """
    res = script(project["home"], "--release-only", "-y", "--repo", str(project["repo"]),
                 "--downloads", str(project["tmp"]))
    assert res.returncode == 0, res.stdout + res.stderr
    assert "v0.2.0 - newer" in res.stdout
    assert project["log"].read_text().splitlines() == ["install v0.2.0", "reload"]
    res = script(project["home"], "--list", "--repo", str(project["repo"]),
                 "--downloads", str(project["tmp"]))
    assert "v0.2.0 - installed" in res.stdout


def make_archive(project: dict[str, Path], release: str, base_tree: str | None = None,
                 version: str = "", name_version: str = "") -> Path:
    """Build a patch archive for a feature branch on develop.

    Args:
        project: Fixture.
        release: Value of ``release`` in patch.info.
        base_tree: Tree to write as base; default the real one.
        version: Value of ``version`` in patch.info; empty for none.
        name_version: Version in the archive name (``-vX.Y.Z``); empty for none.

    Returns:
        The archive in the download folder.
    """
    work = project["tmp"] / "work"
    if not work.exists():
        git(project["tmp"], "clone", "-q", str(project["origin"]), str(work))
        git(work, "switch", "-q", "-c", "feature/demo", "origin/develop")
        (work / "NEW.md").write_text("new\n", encoding="utf-8")
        git(work, "add", "NEW.md")
        git(work, "commit", "-q", "-m", "Add a note")
    out = project["tmp"] / "pack" / "filetag-feature-demo"
    out.mkdir(parents=True, exist_ok=True)
    git(work, "format-patch", "-q", "-o", str(out), "origin/develop..feature/demo")
    (out / "patch.info").write_text(
        "branch=feature/demo\nbase=develop\n"
        f"base_tree={base_tree or git(work, 'rev-parse', 'origin/develop^{tree}')}\n"
        f"tree={git(work, 'rev-parse', 'HEAD^{tree}')}\nrelease={release}\n"
        + (f"version={version}\n" if version else "") + "message=A note\n",
        encoding="utf-8")
    dl = project["tmp"] / "dl"
    dl.mkdir(exist_ok=True)
    target = dl / f"filetag-feature-demo{'-v' + name_version if name_version else ''}.tar.gz"
    with tarfile.open(target, "w:gz") as tar:
        tar.add(out, arcname="filetag-feature-demo")
    return target


def test_script_applies_an_archive_and_releases(project: dict[str, Path]) -> None:
    """Step 2: guards pass, git am applies, release.sh runs; an older archive is kept.

    Args:
        project: Fixture.
    """
    archive = make_archive(project, "minor")
    state = project["home"] / ".local" / "share" / "filetag" / "releases"
    state.mkdir(parents=True)
    (state / archive.name).write_text("older delivery", encoding="utf-8")
    res = script(project["home"], "-y", "--repo", str(project["repo"]), "--downloads",
                 str(archive.parent))
    assert res.returncode == 0, res.stdout + res.stderr
    assert "release.sh minor -m A note --yes" in project["log"].read_text()
    assert git(project["repo"], "show", "feature/demo:NEW.md") == "new"
    assert (state / archive.name).exists() and not archive.exists()
    kept = state / (archive.name + ".~1~")
    assert kept.read_text(encoding="utf-8") == "older delivery"  # never overwritten


def test_script_merge_only_and_stale_copies(project: dict[str, Path]) -> None:
    """release=none merges only; older browser copies are moved, never deleted.

    Args:
        project: Fixture.
    """
    archive = make_archive(project, "none")
    older = archive.with_name("filetag-feature-demo (1).tar.gz")
    older.write_bytes(archive.read_bytes())
    os.utime(older, (1, 1))
    res = script(project["home"], "-y", "--repo", str(project["repo"]), "--downloads",
                 str(archive.parent))
    assert res.returncode == 0, res.stdout + res.stderr
    assert "release.sh --merge-only --yes" in project["log"].read_text()
    stale = project["home"] / ".local" / "share" / "filetag" / "releases" / "stale"
    assert (stale / older.name).exists()


def test_script_stops_on_a_foreign_base(project: dict[str, Path]) -> None:
    """A base tree that differs from develop stops before anything is applied.

    Args:
        project: Fixture.
    """
    archive = make_archive(project, "minor", base_tree="0" * 40)
    res = script(project["home"], "-y", "--repo", str(project["repo"]), "--downloads",
                 str(archive.parent))
    assert res.returncode == 1 and "STOPP: develop differs" in res.stdout
    assert archive.exists() and "release.sh" not in project["log"].read_text()


def test_script_skips_an_archive_applied_before(project: dict[str, Path]) -> None:
    """An archive whose result tree is on origin/develop is moved, not applied again.

    Args:
        project: Fixture.
    """
    archive = make_archive(project, "minor", base_tree="0" * 40)
    git(project["tmp"] / "work", "push", "-q", "origin", "feature/demo:develop")
    res = script(project["home"], "--repo", str(project["repo"]), "--downloads",
                 str(archive.parent))
    assert res.returncode == 0, res.stdout + res.stderr
    assert "already applied: feature/demo" in res.stdout
    assert "applied before: feature/demo" in res.stdout and "no patch applied" in res.stdout
    assert "release.sh" not in project["log"].read_text()  # step 1 only installed
    releases = project["home"] / ".local" / "share" / "filetag" / "releases"
    assert (releases / archive.name).exists() and not archive.exists()
    assert git(project["repo"], "branch", "--list", "feature/demo") == ""


def test_script_resume_and_abandon(project: dict[str, Path], tmp_path: Path) -> None:
    """--resume and --abandon are passed to tools/release.sh of the clone.

    Args:
        project: Fixture.
        tmp_path: Temporary folder.
    """
    for flag in ("--resume", "--abandon"):
        res = script(project["home"], flag, "--repo", str(project["repo"]))
        assert res.returncode == 0, res.stdout + res.stderr
        assert f"release.sh {flag}" in project["log"].read_text()
    res = script(project["home"], "--resume", "--repo", str(tmp_path / "none"))
    assert res.returncode == 1 and "needs the clone" in res.stdout


def test_script_versioned_archive_counts_units(project: dict[str, Path]) -> None:
    """A planned version that fits is shown, asked, released and counted.

    Args:
        project: Fixture.
    """
    archive = make_archive(project, "minor", version="0.3.0", name_version="0.3.0")
    res = script(project["home"], "--repo", str(project["repo"]), "--downloads", str(archive.parent),
                 input_text="y\n")
    assert res.returncode == 0, res.stdout + res.stderr
    out = res.stdout
    assert "patch archives:    1, applied oldest first" in out
    assert "  1  pending  feature  demo" in out and "v0.3.0   filetag-feature-demo-v0.3.0.tar.gz" in out
    assert "=== Archive 1/1  filetag-feature-demo-v0.3.0.tar.gz" in out
    assert "release: minor -> v0.3.0 - A note" in out
    assert "result: done, released as minor v0.3.0 (0:0" in out
    assert "Result: 1 applied, 0 skipped - 0:0" in out


@pytest.mark.parametrize("release, version, name_version, message", [
    ("patch", "0.3.0", "0.3.0", "STOPP: planned v0.3.0, but the release would be v0.2.1 (newest tag v0.2.0 + patch)"),
    ("minor", "0.3.0", "0.4.0", "STOPP: the archive name says v0.4.0, its patch.info version=0.3.0"),
    ("none", "0.3.0", "", "STOPP: release=none brings no version, but patch.info plans version=0.3.0"),
])
def test_script_stops_on_a_wrong_planned_version(project: dict[str, Path], release: str, version: str,
                                                 name_version: str, message: str) -> None:
    """A planned version that does not fit stops before anything is applied.

    Args:
        project: Fixture.
        release: Part in patch.info.
        version: Planned version in patch.info.
        name_version: Version in the archive name.
        message: Expected stop line.
    """
    archive = make_archive(project, release, version=version, name_version=name_version)
    res = script(project["home"], "-y", "--repo", str(project["repo"]), "--downloads", str(archive.parent))
    assert res.returncode == 1 and message in res.stdout, res.stdout
    assert archive.exists() and "release.sh" not in project["log"].read_text()
    assert git(project["repo"], "branch", "--list", "feature/demo") == ""


def test_script_counts_a_declined_archive(project: dict[str, Path]) -> None:
    """An archive that is not confirmed stays, is named and counted as skipped.

    Args:
        project: Fixture.
    """
    archive = make_archive(project, "minor")
    res = script(project["home"], "--repo", str(project["repo"]), "--downloads", str(archive.parent),
                 input_text="n\n")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "result: skipped, not confirmed" in res.stdout and "not confirmed: feature/demo" in res.stdout
    assert "Result: 0 applied, 1 skipped" in res.stdout and archive.exists()
