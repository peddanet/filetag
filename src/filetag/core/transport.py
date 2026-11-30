"""Starts a worker locally or through SSH and exchanges one job with it."""
from __future__ import annotations

import json
import shlex
import shutil
import subprocess  # nosec B404
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import IO, Any

from filetag.protocol import Job, ProtocolError, Result

LOCAL = "local"
REMOTE_WORKER = "~/.local/bin/filetag-worker"
BLOCK = 1024 * 1024
Progress = Callable[[dict[str, Any]], None]
SSH_OPTIONS = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
               "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=4")


@dataclass(frozen=True)
class WorkerTransport:
    """Way to reach one worker.

    Attributes:
        host: ``local`` or an SSH destination such as ``gpu-box``.
        worker: Worker program; default depends on ``host``.
    """

    host: str = LOCAL
    worker: str | None = None

    def command(self, action: str, *arguments: str) -> list[str]:
        """Build the command line.

        Args:
            action: Worker sub-command.
            *arguments: Further arguments, e.g. a model name; quoted for the
                remote shell.

        Returns:
            Program and arguments.

        Raises:
            RuntimeError: A needed program is missing, or the host is unsafe.
        """
        if self.host == LOCAL:
            program = shutil.which(self.worker or "filetag-worker")
            if program is None:
                raise RuntimeError("filetag-worker is not installed here")
            return [program, action, *arguments]
        if self.host.startswith("-"):
            raise RuntimeError(f"invalid host name: {self.host}")
        ssh = shutil.which("ssh")
        if ssh is None:
            raise RuntimeError("ssh is not installed")
        remote = " ".join([self.worker or REMOTE_WORKER, action, *(shlex.quote(a) for a in arguments)])
        return [ssh, *SSH_OPTIONS, "--", self.host, remote]

    def ask(self, action: str, *arguments: str, show_progress: bool = False, data: str | None = None) -> Any:
        """Run a worker sub-command that answers with JSON.

        Args:
            action: Worker sub-command (``ps``, ``show``, ``pull``, ``rm``, ``segment``, ``pieces``).
            *arguments: Its arguments.
            show_progress: True lets the worker's standard error through to
                this terminal (progress of ``pull`` and ``segment``); else it is
                kept for the error message.
            data: Text for the worker's standard input; None gives it none.

        Returns:
            The decoded answer.

        Raises:
            RuntimeError: The worker failed or gave no JSON.
        """
        extra: dict[str, Any] = {} if data is None else {"input": data}
        done = subprocess.run(self.command(action, *arguments), stdout=subprocess.PIPE,  # nosec B603
                              stderr=None if show_progress else subprocess.PIPE, text=True, check=False,
                              **extra)
        if done.returncode != 0:
            raise RuntimeError((done.stderr or "").strip() or f"the worker failed: {action}")
        try:
            return json.loads(done.stdout)
        except ValueError as exc:
            raise RuntimeError(f"the worker gave no valid answer to {action}") from exc

    def receive(self, action: str, *arguments: str, write: Callable[[bytes], None]) -> None:
        """Run a worker sub-command whose standard output is binary data.

        Args:
            action: Worker sub-command (``pieces``).
            *arguments: Its arguments.
            write: Receives the data block by block.

        Raises:
            RuntimeError: The worker failed; its error output is the message.
        """
        with subprocess.Popen(self.command(action, *arguments), stdin=subprocess.DEVNULL,  # nosec B603
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            assert proc.stdout is not None and proc.stderr is not None  # nosec B101 - set by PIPE
            errors: list[bytes] = []
            stdout, stderr = proc.stdout, proc.stderr
            reader = threading.Thread(target=lambda: errors.append(stderr.read()), daemon=True)
            reader.start()
            for block in iter(lambda: stdout.read(BLOCK), b""):
                write(block)
            code = proc.wait()
            reader.join(timeout=60)
        if code != 0:
            message = b"".join(errors).decode(errors="replace").strip()
            raise RuntimeError(message or f"the worker failed: {action}")

    def models(self) -> list[dict[str, Any]]:
        """Ask the worker for its installed models.

        Returns:
            One record per model.

        Raises:
            RuntimeError: The worker cannot be reached or gives no valid list.
        """
        done = subprocess.run(self.command("models"), capture_output=True,  # nosec B603
                              text=True, check=False)
        if done.returncode != 0:
            raise RuntimeError(done.stderr.strip() or "the worker gave no model list")
        try:
            models: list[dict[str, Any]] = json.loads(done.stdout)
        except ValueError as exc:
            raise RuntimeError("the worker gave no valid model list") from exc
        return models

    def run_job(self, job: Job, path: str, progress: Progress) -> Result:
        """Send the job and the file, then wait for the result.

        Args:
            job: The job.
            path: File to send.
            progress: Receives the progress events of the worker.

        Returns:
            The result of the worker.

        Raises:
            RuntimeError: The connection failed or no valid result arrived.
        """
        with subprocess.Popen(self.command("job"), stdin=subprocess.PIPE,  # nosec B603
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            stdin, stdout, stderr = process.stdin, process.stdout, process.stderr
            assert stdin and stdout and stderr  # nosec B101
            output: list[bytes] = []
            sender = threading.Thread(target=self._send, args=(job, path, stdin), daemon=True)
            reader = threading.Thread(target=lambda: output.append(stdout.read()), daemon=True)
            sender.start()
            reader.start()
            notes: list[str] = []
            try:
                for raw in stderr:
                    self._event(raw, progress, notes)
                process.wait()
            finally:
                if process.poll() is None:  # interrupted: do not leave the worker running
                    process.terminate()
            reader.join()
            sender.join(timeout=5)
        try:
            return Result.from_json(b"".join(output).decode("utf-8", errors="replace"))
        except ProtocolError as exc:
            detail = "; ".join(notes[-3:]) or str(exc)
            raise RuntimeError(f"no valid result from the worker: {detail}") from exc

    @staticmethod
    def _send(job: Job, path: str, target: IO[bytes]) -> None:
        """Write the job line and the file.

        Args:
            job: The job.
            path: File to send.
            target: Standard input of the worker.
        """
        try:
            with target, open(path, "rb") as source:
                target.write(job.to_json().encode() + b"\n")
                shutil.copyfileobj(source, target, BLOCK)
        except OSError:
            pass  # the worker ended early; its result or error text explains why

    @staticmethod
    def _event(raw: bytes, progress: Progress, notes: list[str]) -> None:
        """Handle one line of the error stream.

        Args:
            raw: The line.
            progress: Receiver of progress events.
            notes: Collects lines that are no events, such as SSH errors.
        """
        text = raw.decode("utf-8", errors="replace").strip()
        try:
            event = json.loads(text)
        except ValueError:
            event = None
        if isinstance(event, dict):
            progress(event)
        elif text:
            notes.append(text)
