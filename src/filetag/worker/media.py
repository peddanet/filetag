"""Duration, frames, sound levels and cuts of a video through ffprobe and ffmpeg."""
from __future__ import annotations

import math
import shutil
import subprocess  # nosec B404
import sys
from array import array
from collections.abc import Callable, Sequence
from pathlib import Path

from filetag.worker.errors import WorkerError

THUMB_SIZE = (64, 36)
LEVEL_RATE = 8000
Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[bytes]"]


def run_program(command: Sequence[str]) -> "subprocess.CompletedProcess[bytes]":
    """Run a program without a shell and capture its output.

    Args:
        command: Program and arguments.

    Returns:
        The finished process.
    """
    return subprocess.run(list(command), capture_output=True, check=False)  # nosec B603


class MediaTools:
    """Wraps the two media programs.

    Attributes:
        runner: Function that runs a command.
        which: Function that locates a program.
    """

    def __init__(self, runner: Runner = run_program,
                 which: Callable[[str], str | None] = shutil.which):
        """Inject the program runner.

        Args:
            runner: Function that runs a command.
            which: Function that locates a program.
        """
        self.runner = runner
        self.which = which

    def _program(self, name: str) -> str:
        """Locate a program.

        Args:
            name: Program name.

        Returns:
            Its path.

        Raises:
            WorkerError: The program is not installed.
        """
        path = self.which(name)
        if path is None:
            raise WorkerError(f"{name} is not installed")
        return path

    def duration(self, video: Path) -> float:
        """Read the length of a video.

        Args:
            video: Video file.

        Returns:
            Duration in seconds.

        Raises:
            WorkerError: The length cannot be read.
        """
        done = self.runner([self._program("ffprobe"), "-v", "error", "-show_entries",
                            "format=duration", "-of", "default=nk=1:nw=1", str(video)])
        try:
            value = float(done.stdout.decode().strip())
        except ValueError as exc:
            reason = done.stderr.decode(errors="replace").strip().splitlines()
            detail = f" (ffprobe: {reason[-1][-200:]})" if reason else ""
            raise WorkerError(f"the video duration cannot be read{detail}") from exc
        if done.returncode != 0 or value <= 0:
            raise WorkerError("the video has no usable duration")
        return value

    def frame(self, video: Path, second: float, target: Path) -> Path:
        """Cut one frame, at most 1280 pixels wide.

        Args:
            video: Video file.
            second: Position in seconds.
            target: JPEG file to write.

        Returns:
            The written file.

        Raises:
            WorkerError: ffmpeg produced no frame.
        """
        done = self.runner([self._program("ffmpeg"), "-loglevel", "error", "-ss",
                            f"{second:.3f}", "-i", str(video), "-frames:v", "1", "-vf",
                            "scale='min(1280,iw)':-2", "-q:v", "3", "-y", str(target)])
        if done.returncode != 0 or not target.exists():
            raise WorkerError(f"no frame could be cut at {second:.1f} s")
        return target

    @staticmethod
    def _cause(done: "subprocess.CompletedProcess[bytes]") -> str:
        """Name the cause a program reported.

        Args:
            done: Finished process.

        Returns:
            `` (ffmpeg: <last line of its error output>)`` or an empty text.
        """
        lines = done.stderr.decode(errors="replace").strip().splitlines()
        return f" (ffmpeg: {lines[-1][-200:]})" if lines else ""

    def jpeg(self, video: Path, second: float, width: int = 1024) -> bytes:
        """Cut one frame as JPEG bytes, scaled to a width.

        Args:
            video: Video file.
            second: Position in seconds.
            width: Width in pixels; the height keeps the aspect ratio.

        Returns:
            The JPEG data.

        Raises:
            WorkerError: ffmpeg produced no frame.
        """
        done = self.runner([self._program("ffmpeg"), "-v", "error", "-ss", f"{second:.2f}", "-i",
                            str(video), "-frames:v", "1", "-vf", f"scale={width}:-2", "-f",
                            "image2pipe", "-vcodec", "mjpeg", "-"])
        if done.returncode != 0 or not done.stdout:
            raise WorkerError(f"no frame could be cut at {second:.1f} s{self._cause(done)}")
        return done.stdout

    def thumb(self, video: Path, second: float) -> bytes:
        """Cut one small grey frame for picture comparisons.

        Args:
            video: Video file.
            second: Position in seconds.

        Returns:
            Raw grey pixels, ``64 x 36`` bytes.

        Raises:
            WorkerError: ffmpeg produced no frame.
        """
        width, height = THUMB_SIZE
        done = self.runner([self._program("ffmpeg"), "-v", "error", "-ss", f"{second:.2f}", "-i",
                            str(video), "-frames:v", "1", "-vf", f"scale={width}:{height},format=gray",
                            "-f", "rawvideo", "-"])
        if done.returncode != 0 or len(done.stdout) != width * height:
            raise WorkerError(f"no thumbnail could be cut at {second:.1f} s{self._cause(done)}")
        return done.stdout

    def levels(self, video: Path, start: float, end: float, step: float = 0.5) -> list[float]:
        """Measure the loudness of the sound track.

        The sound is decoded as mono, 8 kHz, signed 16 bit; every ``step``
        seconds give one RMS value in dBFS (0 = loudest, about -85 = silence).

        Args:
            video: Video file.
            start: First second.
            end: Last second.
            step: Seconds per value.

        Returns:
            The values in time order; a trailing part shorter than ``step`` is dropped.

        Raises:
            WorkerError: ffmpeg could not decode the sound.
        """
        start = max(0.0, start)
        done = self.runner([self._program("ffmpeg"), "-v", "error", "-ss", f"{start:.2f}", "-t",
                            f"{max(1.0, end - start):.2f}", "-i", str(video), "-vn", "-ac", "1",
                            "-ar", str(LEVEL_RATE), "-f", "s16le", "-"])
        if done.returncode != 0:
            raise WorkerError(f"the sound from {start:.0f} s cannot be read{self._cause(done)}")
        raw = done.stdout[:len(done.stdout) // 2 * 2]
        samples = array("h", raw)
        if sys.byteorder == "big":  # pragma: no cover - s16le is little-endian
            samples.byteswap()
        size = max(1, int(LEVEL_RATE * step))
        values = []
        for k in range(0, len(samples) - size + 1, size):
            power = math.fsum(x * x for x in samples[k:k + size]) / size
            values.append(20 * math.log10(math.sqrt(power) / 32768 + 1e-9))
        return values

    def pcm16(self, video: Path, start: float, end: float, rate: int = 16000) -> bytes:
        """Decode the sound of a stretch as mono, signed 16 bit, little-endian samples.

        The arguments are those of the prototype ``aicd_listen`` v2, which wrote
        the same samples into a WAV file; here they stay in memory.

        Args:
            video: Video file.
            start: First second.
            end: Last second.
            rate: Samples per second (16000 for the speech model).

        Returns:
            The raw samples.

        Raises:
            WorkerError: ffmpeg could not decode the sound.
        """
        done = self.runner([self._program("ffmpeg"), "-v", "error", "-ss", f"{start:.2f}", "-t",
                            f"{end - start:.2f}", "-i", str(video), "-vn", "-ac", "1", "-ar", str(rate),
                            "-c:a", "pcm_s16le", "-f", "s16le", "-"])
        if done.returncode != 0 or not done.stdout:
            raise WorkerError(f"the sound from {start:.0f} s cannot be read{self._cause(done)}")
        return done.stdout[:len(done.stdout) // 2 * 2]

    def cut(self, video: Path, start: float, end: float, target: Path,
            tags: dict[str, str] | None = None) -> Path:
        """Copy a stretch of a video into a new file without re-encoding.

        The cut lands on key frames, so neighbouring pieces overlap by a few
        seconds; nothing is lost.

        Args:
            video: Video file.
            start: First second.
            end: Last second.
            target: File to write; it must not exist.
            tags: Metadata such as ``title``, ``artist``, ``album``.

        Returns:
            The written file.

        Raises:
            WorkerError: The target exists or ffmpeg failed.
        """
        if target.exists():
            raise WorkerError(f"{target.name} exists already; it is not overwritten")
        meta: list[str] = []
        for key, value in (tags or {}).items():
            meta += ["-metadata", f"{key}={value}"]
        done = self.runner([self._program("ffmpeg"), "-v", "error", "-ss", f"{start:.2f}", "-to",
                            f"{end:.2f}", "-i", str(video), "-map", "0", "-c", "copy", *meta, "-n",
                            str(target)])
        if done.returncode != 0 or not target.exists():
            raise WorkerError(f"{target.name} could not be cut{self._cause(done)}")
        return target
