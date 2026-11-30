"""Talk boundaries from the loudness of the sound track (category D of the prototype).

Loudness values are dBFS per ``step`` seconds (0.5 s by default; ffmpeg,
mono, 8 kHz, s16le in the prototype). The functions here only compute; the
values come from a callable ``levels(lo, hi) -> list[float]``, so tests and
cached level arrays need no video. Silence is sought 20 dB below the speech
level first; where a changeover has quiet music, 14 and then 9 dB are tried.

O-7 of the handover applies: silence is not a boundary by itself - inside a
pre-interview there may be quiet stretches. Such places are marked CHECK and
corrected by speech markers or by hand.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from filetag.split.pieces import Talk
from filetag.split.timetable import hms

Levels = Callable[[float, float], list[float]]


@dataclass
class SoundSettings:
    """Settings of the sound-based boundaries (defaults of prototype v12).

    Attributes:
        step: Seconds per loudness value.
        start_silence: Shortest pause before a talk start.
        end_silence: Shortest pause that ends a talk.
        fallback_pauses: Shorter pauses tried when no ``end_silence`` exists.
        gaps: dB below the speech level that count as quiet, strictest first.
        min_talk: No end and no next start earlier than this after a talk start.
        listen_back: First window before the picture-based start; grows to 2x and 3x.
        listen_ahead: Window after the picture-based start.
        intro_sound: Seconds kept before the first word.
        tail: Allowance after the scheduled end before a break.
        silent_level: A pre-talk stretch whose windowed mean never exceeds
            this level (dBFS) is silent and joins the pause (G5).
        silent_window: Window of that mean in seconds (values of 1 s).
    """

    step: float = 0.5
    start_silence: float = 15.0
    end_silence: float = 30.0
    fallback_pauses: tuple[float, ...] = (15.0, 8.0)
    gaps: tuple[float, ...] = (20.0, 14.0, 9.0)
    min_talk: float = 900.0
    listen_back: float = 300.0
    listen_ahead: float = 60.0
    intro_sound: float = 2.0
    tail: float = 600.0
    silent_level: float = -50.0
    silent_window: int = 5


def silences(values: list[float], start: float, minimum: float, step: float = 0.5,
             gap: float = 20.0) -> list[tuple[float, float]]:
    """Find silent stretches of at least ``minimum`` seconds.

    Args:
        values: Loudness per ``step`` seconds (dBFS).
        start: Position of the first value.
        minimum: Shortest stretch in seconds.
        step: Seconds per value.
        gap: dB below the speech level (90th percentile) that count as silent.

    Returns:
        ``(begin, end)`` positions; the whole window when it holds no speech at all.
    """
    if not values:
        return []
    loud = sorted(values)[int(len(values) * 0.9)]
    if loud < -55:
        return [(start, start + len(values) * step)]
    limit = loud - gap
    found: list[tuple[float, float]] = []
    begin: int | None = None
    for k, value in enumerate(values + [0.0]):
        if value < limit and k < len(values):
            begin = k if begin is None else begin
        elif begin is not None:
            if (k - begin) * step >= minimum:
                found.append((start + begin * step, start + k * step))
            begin = None
    return found


class _Quiet:
    """Silent stretches of windows, with the loudness values cached per window.

    Attributes:
        levels: Source of loudness values.
        settings: Thresholds.
        cache: Values per window.
    """

    def __init__(self, levels: Levels, settings: SoundSettings) -> None:
        """Store the source.

        Args:
            levels: Source of loudness values.
            settings: Thresholds.
        """
        self.levels = levels
        self.settings = settings
        self.cache: dict[tuple[float, float], list[float]] = {}

    def parts(self, lo: float, hi: float, minimum: float,
              lengths: tuple[float, ...] = ()) -> tuple[list[tuple[float, float]], float, float]:
        """Find quiet stretches; strict thresholds and long pauses first.

        Args:
            lo: Window start.
            hi: Window end.
            minimum: First pause length tried.
            lengths: Shorter pause lengths tried next.

        Returns:
            The stretches, the gap in dB and the pause length that found them;
            ``([], 0, 0)`` when nothing is quiet.
        """
        key = (round(lo, 1), round(hi, 1))
        if key not in self.cache:
            self.cache[key] = self.levels(lo, hi)
        for length in (minimum,) + lengths:
            for gap in self.settings.gaps:
                found = silences(self.cache[key], lo, length, self.settings.step, gap)
                if found:
                    return found, gap, length
        return [], 0.0, 0.0


def _note(talk: Talk, text: str) -> None:
    """Append a reason to the note of a talk.

    Args:
        talk: Talk.
        text: Reason.
    """
    talk.note = f"{talk.note}; {text}" if talk.note else text


def _starts(talks: list[Talk], quiet: _Quiet, length: float, log: Callable[[str], None]) -> None:
    """Move every talk start to the end of the last quiet stretch before it.

    Args:
        talks: Talks with picture-based starts (changed in place).
        quiet: Source of quiet stretches.
        length: Length of the recording.
        log: Receives one line per talk.
    """
    s = quiet.settings
    previous = 0.0
    for talk in talks:
        base = talk.talk
        floor = previous + s.min_talk if previous else 0.0
        hi = min(length, base + s.listen_ahead)
        parts: list[tuple[float, float]] = []
        gap, lo = 0.0, 0.0
        # the speaker may start long before the card disappears (room 3, 14:25),
        # so the window grows backwards until a quiet stretch is found
        for back in (s.listen_back, 2 * s.listen_back, 3 * s.listen_back):
            lo = max(0.0, floor, base - back)
            parts, gap, _ = quiet.parts(lo, hi, s.start_silence)
            parts = [part for part in parts if part[1] <= hi - 1]
            if parts or lo <= floor:
                break
        if parts:
            talk.talk = max(lo, parts[-1][1] - s.intro_sound)
            talk.start_source = "sound"
            log(f"{talk.slot.start} start by sound {hms(talk.talk)} "
                f"(picture {hms(base)}, {talk.talk - base:+.0f} s, {gap:.0f} dB)")
            if gap < s.gaps[0] or base - talk.talk > s.listen_back:
                _note(talk, f"start {(talk.talk - base) / 60:+.1f} min from picture at {gap:.0f} dB")
        else:
            _note(talk, "no silence before talk")
            log(f"{talk.slot.start} start by sound: nothing quiet near {hms(base)}, picture kept")
        previous = talk.talk


def by_sound(talks: list[Talk], levels: Levels, length: float, scheduled_end: Callable[[Talk], float],
             settings: SoundSettings | None = None,
             log: Callable[[str], None] = lambda line: None) -> None:
    """Move talk starts and ends to the silences of the sound track.

    Args:
        talks: Talks with picture-based starts, in stream order (changed in place).
        levels: Loudness values of a window ``(lo, hi)``.
        length: Length of the recording.
        scheduled_end: Position of the scheduled end of a talk.
        settings: Thresholds; default :class:`SoundSettings`.
        log: Receives one line per boundary.
    """
    s = settings or SoundSettings()
    quiet = _Quiet(levels, s)
    _starts(talks, quiet, length, log)
    for this, nxt in zip(talks, [*talks[1:], None]):
        joined = nxt is not None and not this.break_after
        lo = this.talk + s.min_talk
        hi = min(length, scheduled_end(this) + max(0.0, this.delay) + 2 * s.tail)
        if nxt is not None:
            hi = nxt.talk if joined else min(hi, nxt.talk)
        parts, gap, need = quiet.parts(lo, hi, s.end_silence, s.fallback_pauses) \
            if hi > lo else ([], 0.0, 0.0)
        if parts:
            # a long pause: the first one ends the talk; only short pauses: the
            # last one before the next talk is the changeover
            pick = parts[0] if need >= s.end_silence else parts[-1]
            this.end = pick[0] + s.intro_sound
            this.end_source = "sound"
            log(f"{this.slot.start} end by sound {hms(this.end)} ({gap:.0f} dB, {need:.0f} s pause)")
            if gap < s.gaps[0] or need < s.end_silence:
                _note(this, f"end at {gap:.0f} dB/{need:.0f} s")
        else:
            this.end = hi
            _note(this, "no silence after talk")
            log(f"{this.slot.start} end by sound: nothing quiet, end {hms(this.end)}")
        if joined and nxt is not None and "no silence before talk" in nxt.note \
                and 0 < nxt.talk - this.end <= s.min_talk:
            nxt.talk = this.end            # the changeover is the pause that ended the talk
            nxt.start_source = this.end_source
            nxt.note = nxt.note.replace("no silence before talk", "start = end of previous talk")
            log(f"{nxt.slot.start} start set to end of previous talk {hms(nxt.talk)}")
        if nxt is not None:
            nxt.clip = min(nxt.talk, max(this.end, nxt.clip if not joined else this.end))
            nxt.clip_source = this.end_source if nxt.clip == this.end else \
                nxt.start_source if nxt.clip == nxt.talk else nxt.clip_source


def is_silent(values: list[float], settings: SoundSettings | None = None) -> bool:
    """Tell whether a stretch holds no speech (G5).

    Args:
        values: Loudness per second (dBFS).
        settings: Threshold and window; default :class:`SoundSettings`.

    Returns:
        True if no windowed mean exceeds the silence level.
    """
    s = settings or SoundSettings()
    if not values:
        return False
    size = max(1, min(s.silent_window, len(values)))
    windows = [sum(values[k:k + size]) / size for k in range(0, len(values) - size + 1)]
    return max(windows) < s.silent_level


def mark_silent_pre(talks: list[Talk], levels_per_second: Levels, settings: SoundSettings | None = None,
                    min_piece: float = 20.0) -> None:
    """Mark silent pre-programmes so that they join the pause.

    Args:
        talks: Talks with final boundaries (changed in place).
        levels_per_second: Loudness values of a window, one per second.
        settings: Threshold and window.
        min_piece: Shorter stretches are not examined.
    """
    for talk in talks:
        if talk.parts or talk.talk - talk.clip < min_piece:
            continue
        talk.pre_silent = is_silent(levels_per_second(talk.clip, talk.talk), settings)
