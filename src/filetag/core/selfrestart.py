"""Replace a running job by the newly installed release, in the same process.

From ``templates/selfrestart.py`` of dev-conventions bundle v23 (chapter
"Live update"), adapted for filetag: :data:`PACKAGE` is ``filetag`` and the
new process gets exactly the arguments of the running one. filetag jobs run
in the foreground and resume by themselves - a file whose analysis is stored
is skipped - so no ``--foreground``, ``-y`` or ``--continue-log`` is needed.
"""
from __future__ import annotations

import os
import subprocess  # nosec B404 - probes the installed release with an argument list
import sys

PACKAGE = "filetag"


class SelfRestart:
    """Restarts the current command with the installed release (``os.execv``).

    The caller decides *when*: only at a safe point, after the last work
    unit is stored and all files are closed. :meth:`installed_version`
    probes the installed release first; the caller switches only if it
    answers with a version different from the running one. The new process
    keeps the PID, the terminal and the arguments of the running one.

    Attributes:
        argv: Arguments of the running command, without the program name.
        log_path: Log file of the job (kept for the template's interface; filetag
            jobs write to the terminal, so it is empty).
        python: Interpreter of the installed release (the running one,
            because the release is reinstalled into the same venv).
        package: Package started with ``python -m``.
        last_error: Reason of the last failed probe.
    """

    TIMEOUT = 60.0

    def __init__(self, argv: list[str], log_path: str = "", python: str | None = None,
                 package: str = PACKAGE) -> None:
        """Store what the new process needs.

        Args:
            argv: Arguments of the running command, without the program name.
            log_path: Log file to continue.
            python: Interpreter; the running one if None.
            package: Package to start with ``-m``.
        """
        self.argv = list(argv)
        self.log_path = log_path
        self.python = python or sys.executable
        self.package = package
        self.last_error = ""

    def command(self) -> list[str]:
        """Build the command line of the new process.

        Returns:
            Argument vector for :func:`os.execv` (element 0 is the program).
        """
        return [self.python, "-m", self.package, *self.argv]

    def installed_version(self) -> str | None:
        """Ask the installed release for its version.

        Returns:
            Version string such as ``1.3.0``, or None if the release does not
            start or answers unexpectedly (reason in :attr:`last_error`).
        """
        self.last_error = ""
        try:
            res = subprocess.run([self.python, "-m", self.package, "--version"],  # nosec B603
                                 capture_output=True, text=True, check=False,
                                 timeout=self.TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as err:
            self.last_error = f"{self.python}: {err}"
            return None
        words = res.stdout.split()
        if res.returncode != 0 or len(words) < 2:
            tail = (res.stderr.strip().splitlines() or [res.stdout.strip()])[-1:]
            self.last_error = f"exit code {res.returncode}: {' '.join(tail)[:300]}"
            return None
        return words[1]

    def execute(self) -> None:
        """Replace the current process by the new one; returns only on failure.

        Raises:
            OSError: If the program cannot be started.
        """
        sys.stdout.flush()
        sys.stderr.flush()
        cmd = self.command()
        os.execv(cmd[0], cmd)  # nosec B606
