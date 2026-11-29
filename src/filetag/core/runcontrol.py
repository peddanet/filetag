"""Live update of running jobs: request, safe point, switch (dev-conventions "Live update").

A long job (today ``filetag analyze`` over many files) registers itself in
the folder ``jobs/`` of the state folder. ``filetag reload`` - called by
``filetag update`` after it installed a newer release - writes a request
file for every running job. The job looks for its request only at a safe
point: after a work unit (one file) is stored in the database. If the
installed release answers with another version, the job ends its run in the
database with the status ``switched`` and replaces its process image with the
new release (same PID, same terminal, same arguments); already analysed files
are skipped by the new process, so the work continues where it stopped.

Files in ``<state>/jobs/`` (all owned by the user, mode 600):

* ``<pid>.job`` - JSON: pid, command, arguments, version, start time
* ``<pid>.restart`` - request written by ``filetag reload``
* ``<pid>.answer`` - one line written by the job: ``switched A -> B`` or
  ``kept: <reason>``
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from filetag import __version__
from filetag.core.selfrestart import SelfRestart

JOBS = "jobs"


def _alive(pid: int) -> bool:
    """Tell whether a process exists.

    Args:
        pid: Process id.

    Returns:
        True if a process with this id exists (also one of another user).
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@dataclass
class JobInfo:
    """A registered job.

    Attributes:
        pid: Process id.
        command: Sub-command, e.g. ``analyze``.
        version: Release the job runs.
        started: UTC start time (ISO 8601).
    """

    pid: int
    command: str
    version: str
    started: str


class RunControl:
    """Registration of one running job and its switch to a new release.

    Attributes:
        folder: ``<state>/jobs``.
        pid: Own process id.
        command: Sub-command of the job.
        restart: Builds the new process and probes the installed release.
        running: Version of the running code.
    """

    def __init__(self, state: Path, command: str, argv: list[str],
                 restart: SelfRestart | None = None, pid: int | None = None,
                 running: str = __version__) -> None:
        """Prepare the control of one job.

        Args:
            state: State folder of filetag.
            command: Sub-command, e.g. ``analyze``.
            argv: Arguments of the job without the program name.
            restart: Restarter; default ``SelfRestart(argv)``.
            pid: Process id; default the own one.
            running: Version of the running code.
        """
        self.folder = Path(state) / JOBS
        self.pid = os.getpid() if pid is None else pid
        self.command = command
        self.argv = list(argv)
        self.restart = restart or SelfRestart(self.argv)
        self.running = running

    def _path(self, suffix: str) -> Path:
        """Path of one of the own files.

        Args:
            suffix: ``job``, ``restart`` or ``answer``.

        Returns:
            The path.
        """
        return self.folder / f"{self.pid}.{suffix}"

    def register(self) -> None:
        """Write the job file; an earlier answer of the same PID is removed."""
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        data = {"pid": self.pid, "command": self.command, "argv": self.argv,
                "version": self.running,
                "started": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        path = self._path("job")
        path.write_text(json.dumps(data) + "\n", encoding="utf-8")
        path.chmod(0o600)

    def unregister(self) -> None:
        """Remove the job file and an unanswered request at the end of the job."""
        for suffix in ("job", "restart"):
            self._path(suffix).unlink(missing_ok=True)

    def _answer(self, text: str) -> None:
        """Answer the request and remove it.

        Args:
            text: One line for ``filetag reload``.
        """
        path = self._path("answer")
        path.write_text(text + "\n", encoding="utf-8")
        path.chmod(0o600)
        self._path("restart").unlink(missing_ok=True)

    def switch_wanted(self) -> bool:
        """Check at a safe point whether the job should switch to a new release.

        Without a request nothing is probed. With a request the installed
        release is asked for its version; the request is answered in every
        case, so ``filetag reload --wait`` learns the outcome.

        Returns:
            True if the caller should end its run and call :meth:`switch`.
        """
        if not self._path("restart").exists():
            return False
        installed = self.restart.installed_version()
        if installed is None:
            self._answer(f"kept: installed release does not answer ({self.restart.last_error})")
            return False
        if installed == self.running:
            self._answer(f"kept: installed release is the running one ({installed})")
            return False
        self._answer(f"switched {self.running} -> {installed}")
        return True

    def switch(self) -> None:
        """Replace the process by the installed release; returns only on failure.

        Raises:
            OSError: If the new program cannot be started.
        """
        self.restart.execute()


def running_jobs(state: Path) -> list[JobInfo]:
    """List the registered jobs whose process still exists.

    Job files of ended processes (killed, power loss) are removed: they are
    run-time state of filetag, not user data.

    Args:
        state: State folder of filetag.

    Returns:
        The jobs, ordered by PID.
    """
    folder = Path(state) / JOBS
    jobs: list[JobInfo] = []
    for path in sorted(folder.glob("*.job")) if folder.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            info = JobInfo(int(data["pid"]), str(data["command"]), str(data["version"]),
                           str(data["started"]))
        except (OSError, ValueError, KeyError):
            continue
        if _alive(info.pid):
            jobs.append(info)
        else:
            for suffix in ("job", "restart", "answer"):
                (folder / f"{info.pid}.{suffix}").unlink(missing_ok=True)
    return sorted(jobs, key=lambda job: job.pid)


def request_reload(state: Path, wait: float = 0.0, poll: float = 1.0,
                   sleep: Callable[[float], None] = time.sleep,
                   clock: Callable[[], float] = time.monotonic) -> list[tuple[JobInfo, str]]:
    """Ask every running job to switch to the installed release at its next safe point.

    Args:
        state: State folder of filetag.
        wait: Seconds to wait for the answers; 0 returns at once.
        poll: Seconds between two looks at the answers.
        sleep: Sleep function (tests).
        clock: Monotonic clock (tests).

    Returns:
        Each job with its answer, or ``requested`` if it has not answered yet.
    """
    folder = Path(state) / JOBS
    jobs = running_jobs(state)
    for job in jobs:
        (folder / f"{job.pid}.answer").unlink(missing_ok=True)
        request = folder / f"{job.pid}.restart"
        request.write_text("reload\n", encoding="utf-8")
        request.chmod(0o600)
    deadline = clock() + wait
    answers: dict[int, str] = {}
    while True:
        for job in jobs:
            path = folder / f"{job.pid}.answer"
            if job.pid not in answers and path.exists():
                answers[job.pid] = path.read_text(encoding="utf-8").strip()
        if len(answers) == len(jobs) or clock() >= deadline:
            break
        sleep(poll)
    return [(job, answers.get(job.pid, "requested")) for job in jobs]
