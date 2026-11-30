"""One look for the console output (dev-conventions ``tools/output.sh``).

The same block titles, stages and result lines as the bundle scripts, for
the Python commands of filetag. Colours: never when ``NO_COLOR`` is set (it
wins over ``FORCE_COLOR``); else when ``FORCE_COLOR`` is set or the stream is
a terminal. Without colours the lines are plain text for log files.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import TextIO

WIDTH = 68
COLUMN = 44
_CODE = re.compile(r"\x1b\[[0-9;]*m")


def visible(text: str) -> str:
    """Remove colour codes.

    Args:
        text: Text that may hold colour codes.

    Returns:
        The text as a person sees it.
    """
    return _CODE.sub("", text)


def wants_colour(stream: TextIO, environ: Mapping[str, str] | None = None) -> bool:
    """Decide whether a stream gets colours.

    Args:
        stream: Stream the lines go to.
        environ: Environment; default ``os.environ``.

    Returns:
        True for colours.
    """
    env = os.environ if environ is None else environ
    if env.get("NO_COLOR"):
        return False
    if env.get("FORCE_COLOR"):
        return True
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


def clock_text(seconds: float) -> str:
    """Write a duration as a clock reading.

    Args:
        seconds: Duration.

    Returns:
        ``"0:04"``, ``"3:12"`` or ``"1:02:03"``.
    """
    total = max(0, int(round(seconds)))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


class Look:  # pylint: disable=too-many-instance-attributes
    """Builds the lines in the look of ``templates/output-demo.sh``.

    Attributes:
        bold: Code for bold text.
        dim: Code for dim text.
        red: Code for red.
        green: Code for green.
        yellow: Code for yellow.
        blue: Code for blue.
        cyan: Code for cyan.
        reset: Code that ends a colour.
    """

    def __init__(self, colour: bool = False):
        """Choose plain text or colours.

        Args:
            colour: True for colour codes.
        """
        codes = ("\x1b[1m", "\x1b[2m", "\x1b[31m", "\x1b[32m", "\x1b[33m", "\x1b[34m",
                 "\x1b[36m", "\x1b[0m") if colour else ("",) * 8
        (self.bold, self.dim, self.red, self.green, self.yellow, self.blue, self.cyan,
         self.reset) = codes

    def title(self, text: str) -> str:
        """Level 1: one block of the run.

        Args:
            text: Title.

        Returns:
            ``══ <text> ═══…`` of one width, after an empty line.
        """
        rule = "═" * max(1, WIDTH - len(visible(text)))
        return f"\n{self.bold}{self.cyan}══ {text} {rule}{self.reset}"

    def stage(self, name: str, fact: str = "") -> str:
        """Level 2: one unit or step.

        Args:
            name: For example ``File 2/5``.
            fact: Short text beside it, dim.

        Returns:
            ``▶ <name> <fact>`` after an empty line.
        """
        return f"\n{self.bold}{self.blue}▶ {name}{self.reset} {self.dim}{fact}{self.reset}"

    def _result(self, colour: str, label: str, text: str, right: str) -> str:
        """One result line.

        Args:
            colour: Colour code of the label.
            label: ``✔ PASS`` and the like.
            text: Outcome and essential fact.
            right: Duration or fact on the right, dim.

        Returns:
            The line.
        """
        pad = " " * max(0, COLUMN - len(visible(text)))
        return f"  {colour}{self.bold}{label}{self.reset}  {text}{pad} {self.dim}{right}{self.reset}"

    def passed(self, text: str, right: str = "") -> str:
        """Green result line.

        Args:
            text: Outcome and essential fact.
            right: Duration or fact on the right.

        Returns:
            ``✔ PASS  <text>  <right>``.
        """
        return self._result(self.green, "✔ PASS", text, right)

    def failed(self, text: str, right: str = "") -> str:
        """Red result line.

        Args:
            text: Outcome and cause.
            right: Duration or fact on the right.

        Returns:
            ``✘ FAIL  <text>  <right>``.
        """
        return self._result(self.red, "✘ FAIL", text, right)

    def skipped(self, text: str, right: str = "") -> str:
        """Yellow result line.

        Args:
            text: Why the unit was skipped.
            right: Duration or fact on the right.

        Returns:
            ``– SKIP  <text>  <right>``.
        """
        return self._result(self.yellow, "– SKIP", text, right)

    @staticmethod
    def info(text: str) -> str:
        """Normal indented line.

        Args:
            text: Text.

        Returns:
            The line.
        """
        return f"  {text}"

    def detail(self, text: str) -> str:
        """Dim indented line.

        Args:
            text: Text.

        Returns:
            The line.
        """
        return f"  {self.dim}{text}{self.reset}"

    def note(self, text: str) -> str:
        """Yellow note.

        Args:
            text: Text.

        Returns:
            ``! <text>``.
        """
        return f"  {self.yellow}! {text}{self.reset}"

    def word(self, ok: bool) -> str:
        """Coloured outcome word of a result block.

        Args:
            ok: True for DONE.

        Returns:
            ``DONE`` in green or ``FAILED`` in red, followed by the title colour.
        """
        colour, text = (self.green, "DONE") if ok else (self.red, "FAILED")
        return f"{colour}{text}{self.cyan}"
