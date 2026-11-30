"""Talk starts from the picture: announcement cards found by frame text and frame class.

Port of the picture search of the prototype ``aicd_split`` v12 (categories
A to C of the segmentation handover v2), verified on 31 of 31 talks:

1. the expected position of a talk is its clock time minus the stream start
   plus the delay of the block (reset after every break);
2. a coarse search every ``step`` seconds from ``before`` seconds ahead asks
   for the frame text; a text that matches name or title words is a candidate;
3. the first candidate that the model classifies as announcement card wins;
   without a card, a name match close to the schedule counts;
4. the card bounds are proposed by small grey thumbnails, then verified by the
   model: the card may alternate with sponsor slides, so its end counts only
   when it does not come back within ``gap`` seconds; the end is bisected to
   one second;
5. the talk starts ``intro`` seconds before the card ends.

The functions take their frame source as parameters (``text``/``kind`` of a
:class:`~filetag.split.frames.FrameModel`, thumbnails of
:class:`~filetag.worker.media.MediaTools`), so tests run on cached answers.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Protocol

from filetag.split.pieces import Talk
from filetag.split.timetable import Slot, StreamClock, hms, tokens


class Frames(Protocol):
    """Frame text and frame class of one recording."""

    def text(self, second: float) -> str:
        """Read the visible text of a frame.

        Args:
            second: Position.
        """

    def kind(self, second: float) -> str:
        """Classify a frame: ``announcement``, ``slide``, ``stage`` or ``other``.

        Args:
            second: Position.
        """


class Bounds(Protocol):  # pylint: disable=too-few-public-methods
    """Mechanical card bounds (see :class:`CardTracker`)."""

    def bounds(self, anchor: float, earliest: float, latest: float) -> tuple[float, float, bool]:
        """Propose first and last card second and tell whether the end was reached.

        Args:
            anchor: A position that shows the card.
            earliest: The card is not followed back beyond this.
            latest: The card is not followed beyond this.
        """


class Units(Protocol):
    """Receives the start and the result of every talk (output in units, dev-conventions v24)."""

    def begin(self, number: int, total: int, slot: Slot) -> None:
        """Announce the talk that is searched now.

        Args:
            number: Number of the talk.
            total: Number of talks.
            slot: Timetable line.
        """

    def end(self, talk: Talk) -> None:
        """Report the picture-based boundaries of the talk.

        Args:
            talk: The talk.
        """


@dataclass
class PictureSettings:  # pylint: disable=too-many-instance-attributes
    """Settings of the picture search (defaults of prototype v12).

    Attributes:
        step: Seconds between frames of the coarse search and the card walk.
        before: The search starts this many seconds before the expected position.
        after: The search ends this many seconds after it.
        threshold: Text score that counts as a match.
        margin: A match without card counts only from this many seconds before the schedule.
        min_talk: The next talk is not searched earlier than this after a talk start.
        card_diff: Largest mean thumbnail difference (0-255) that still shows the card.
        gap: Interruptions of the card up to this length are bridged.
        min_card: A shorter card is marked CHECK (animated card?).
        intro: The talk starts this many seconds before the card ends.
        lead: Seconds before the anchor when there is no card.
        pre: Longest stretch before the talk start that belongs to its clip.
        max_shift: A start farther than this from the schedule is marked CHECK.
        tail: Seconds after the scheduled end before a break or at the end.
        width: Frame width sent to the model.
    """

    step: float = 15.0
    before: float = 600.0
    after: float = 900.0
    threshold: float = 0.5
    margin: float = 180.0
    min_talk: float = 900.0
    card_diff: float = 8.0
    gap: float = 60.0
    min_card: float = 60.0
    intro: float = 5.0
    lead: float = 45.0
    pre: float = 900.0
    max_shift: float = 600.0
    tail: float = 600.0
    width: int = 1024


def word_hit(word: str, words: list[str]) -> float:
    """Compare one word with the words of a frame text; reading errors are tolerated.

    Args:
        word: Word of the timetable.
        words: Words of the frame text.

    Returns:
        1 for an equal word, the similarity when it is at least 0.8, else 0.
    """
    best = 0.0
    for candidate in words:
        if candidate == word:
            return 1.0
        if abs(len(candidate) - len(word)) <= 2:
            best = max(best, SequenceMatcher(None, word, candidate).ratio())
    return best if best >= 0.8 else 0.0


def score(slot: Slot, text: str) -> tuple[float, str]:
    """Match a frame text against a timetable line.

    Args:
        slot: Timetable line.
        text: Visible text of a frame.

    Returns:
        The match 0..1 and the timetable words found, separated by spaces.
    """
    words = tokens(text)
    if not words:
        return 0.0, ""
    names, title = slot.names(), slot.title_words()
    name_hits = [name for name in names if word_hit(name, words)]
    title_hits = [word for word in title if word_hit(word, words)]
    name_part = len(name_hits) / len(names) if names else 0.0
    title_part = min(1.0, len(title_hits) / 3) if title else 0.0
    value = max(name_part, title_part, 0.6 * name_part + 0.6 * title_part)
    return min(1.0, value), " ".join(name_hits + title_hits)


def difference(one: bytes, two: bytes) -> float:
    """Mean absolute pixel difference of two thumbnails.

    Args:
        one: Grey pixels.
        two: Grey pixels.

    Returns:
        0..255; 255 when the sizes differ or a thumbnail is empty.
    """
    if not one or len(one) != len(two):
        return 255.0
    return sum(abs(a - b) for a, b in zip(one, two)) / len(one)


class CardTracker:
    """Proposes where a static card starts and ends, by thumbnail comparison.

    Attributes:
        grab: Function that cuts the thumbnail of a second.
        length: Length of the recording.
        settings: Step, gap and difference limit.
        memo: Thumbnails per whole second.
    """

    def __init__(self, grab: Callable[[float], bytes], length: float, settings: PictureSettings) -> None:
        """Store the thumbnail source.

        Args:
            grab: Function that cuts the thumbnail of a second.
            length: Length of the recording.
            settings: Step, gap and difference limit.
        """
        self.grab = grab
        self.length = length
        self.settings = settings
        self.memo: dict[int, bytes] = {}

    def same(self, ref: bytes, second: float) -> bool:
        """Tell whether a frame still shows the card.

        Args:
            ref: Thumbnail of the card.
            second: Position.

        Returns:
            True when the difference stays within ``card_diff``.
        """
        key = int(second)
        if key not in self.memo:
            self.memo[key] = self.grab(float(key))
        return difference(ref, self.memo[key]) <= self.settings.card_diff

    def _bisect(self, ref: bytes, inside: float, outside: float) -> float:
        """Find the last second of the card between a position with and one without it.

        Args:
            ref: Thumbnail of the card.
            inside: Position that shows the card.
            outside: Position that does not.

        Returns:
            The last position (within one second) that shows the card.
        """
        while abs(outside - inside) > 1.0:
            middle = (inside + outside) / 2
            if self.same(ref, middle):
                inside = middle
            else:
                outside = middle
        return inside

    def bounds(self, anchor: float, earliest: float, latest: float) -> tuple[float, float, bool]:
        """Propose the first and the last second of the card around an anchor.

        Args:
            anchor: A position that shows the card.
            earliest: The card is not followed back beyond this.
            latest: The card is not followed beyond this.

        Returns:
            First second, last second, and False when the end was not reached.
        """
        ref = self.grab(anchor)
        step, gap = self.settings.step, self.settings.gap
        floor = max(0.0, earliest)
        pos = anchor
        while pos - step >= floor and self.same(ref, pos - step):
            pos -= step
        first = pos if pos - step < floor else self._bisect(ref, pos, pos - step)
        pos = anchor
        limit = min(self.length - 1, latest)
        while True:
            following = pos + step
            if following > limit:
                return first, pos, False
            if self.same(ref, following):
                pos = following
                continue
            again = next((pos + k * step for k in range(2, int(gap / step) + 2)
                          if pos + k * step <= limit and self.same(ref, pos + k * step)), None)
            if again is None:
                return first, self._bisect(ref, pos, following), True
            pos = again


class Verifier:
    """The model checks and corrects the mechanical card bounds.

    Attributes:
        frames: Frame class source.
        length: Length of the recording.
        settings: Step and gap.
        log: Receives one line per question.
    """

    def __init__(self, frames: Frames, length: float, settings: PictureSettings,
                 log: Callable[[str], None]) -> None:
        """Store the parts.

        Args:
            frames: Frame class source.
            length: Length of the recording.
            settings: Step and gap.
            log: Receives one line per question.
        """
        self.frames = frames
        self.length = length
        self.settings = settings
        self.log = log

    def card(self, second: float) -> bool:
        """Ask whether the announcement card is shown.

        Args:
            second: Position (clamped to the recording).

        Returns:
            True for a card.
        """
        second = min(max(0.0, second), self.length - 1)
        answer = self.frames.kind(second) == "announcement"
        self.log(f"model {hms(second)}: {'card' if answer else 'no card'}")
        return answer

    def returns(self, second: float) -> float | None:
        """Find the card at a position or within ``gap`` seconds after it.

        Args:
            second: Position.

        Returns:
            Where the card was seen, or None.
        """
        if self.card(second):
            return second
        for delta in (self.settings.gap / 3, self.settings.gap):
            if second + delta < self.length - 1 and self.card(second + delta):
                return second + delta
        return None

    def bisect(self, inside: float, outside: float) -> float:
        """Find the last card second between a position with and one without it.

        Args:
            inside: Position with the card.
            outside: Position without it.

        Returns:
            The last card position within one second.
        """
        while abs(outside - inside) > 1.0:
            middle = (inside + outside) / 2
            if self.card(middle):
                inside = middle
            else:
                outside = middle
        return inside

    def end(self, proposal: float, floor: float, latest: float) -> tuple[float, bool]:
        """Verify the last card second near the mechanical proposal.

        Args:
            proposal: Proposed last second.
            floor: The walk back stops here.
            latest: The walk forward stops here.

        Returns:
            The verified last second and False when the end was not reached.
        """
        step = self.settings.step
        pos = proposal
        if not self.card(pos):
            while pos - step > floor and not self.card(pos - step):
                pos -= step
            pos = max(floor, pos - step)
            if not self.card(pos):
                return proposal, False
        while True:
            following = pos + step
            if following > latest:
                return pos, False
            back = self.returns(following)
            if back is None:
                return self.bisect(pos, following), True
            pos = back

    def first(self, proposal: float, earliest: float) -> float:
        """Verify the first card second near the mechanical proposal.

        Args:
            proposal: Proposed first second.
            earliest: The walk back stops here.

        Returns:
            The verified first second.
        """
        step = self.settings.step
        high = proposal
        if not self.card(high):
            while high + step < self.length and not self.card(high + step):
                high += step
                if high - proposal > self.settings.gap * 2:
                    return proposal
            low, high = high, high + step
        else:
            while high - step >= earliest and self.card(high - step):
                high -= step
            if high - step < earliest:
                return high
            low = high - step
        while high - low > 1.0:
            middle = (low + high) / 2
            if self.card(middle):
                high = middle
            else:
                low = middle
        return high


def _note(talk: Talk, text: str) -> None:
    """Append a reason to the note of a talk.

    Args:
        talk: Talk.
        text: Reason.
    """
    talk.note = f"{talk.note}; {text}" if talk.note else text


class _Search:  # pylint: disable=too-few-public-methods
    """One run of the picture search over the timetable.

    Attributes:
        clock: Clock of the stream.
        length: Length of the recording.
        frames: Frame text and class.
        cards: Mechanical card bounds.
        settings: Settings.
        log: Receives the progress lines.
        units: Receives start and result of every talk, if given.
    """

    def __init__(self, clock: StreamClock, length: float, frames: Frames, cards: Bounds,
                 settings: PictureSettings, log: Callable[[str], None], units: Units | None = None) -> None:
        """Store the parts.

        Args:
            clock: Clock of the stream.
            length: Length of the recording.
            frames: Frame text and class.
            cards: Mechanical card bounds.
            settings: Settings.
            log: Receives the progress lines.
            units: Receives start and result of every talk, if given.
        """
        self.units = units
        self.clock = clock
        self.length = length
        self.frames = frames
        self.cards = cards
        self.settings = settings
        self.log = log

    def anchor(self, talk: Talk, floor: float, last: float) -> None:
        """Find the frame that names the talk; an announcement card wins.

        Args:
            talk: Talk (``anchor``, ``score``, ``evidence``, ``kind`` are set).
            floor: First position searched.
            last: Last position searched.
        """
        s = self.settings
        names = set(talk.slot.names())
        fallback: tuple[float, float, str, str] | None = None
        pos = floor
        while pos <= last:
            value, words = score(talk.slot, self.frames.text(pos))
            if value >= s.threshold:
                kind = self.frames.kind(pos)
                if kind == "announcement":
                    talk.score, talk.anchor, talk.evidence, talk.kind = value, pos, words, kind
                    return
                if fallback is None and names & set(words.split()) and pos >= talk.expected - s.margin:
                    fallback = (value, pos, words, kind)
            pos += s.step
        if fallback is not None:
            talk.score, talk.anchor, talk.evidence, talk.kind = fallback

    def card(self, talk: Talk, floor: float, centre: float) -> None:
        """Measure the card around the anchor and put the talk start before its end.

        Args:
            talk: Talk with an announcement anchor.
            floor: The card is not followed back beyond this.
            centre: Expected position plus delay.
        """
        s = self.settings
        earliest = max(floor, talk.anchor - s.pre)
        first, last, closed = self.cards.bounds(talk.anchor, earliest, centre + s.after)
        self.log(f"{talk.slot.start}: card proposed {hms(first)}-{hms(last)}, the model verifies")
        check = Verifier(self.frames, self.length, s, lambda line: self.log(f"  {line}"))
        if closed:
            last, closed = check.end(last, talk.anchor, centre + s.after)
        first = check.first(first, earliest)
        talk.card_first, talk.card_last = first, last
        talk.talk = max(0.0, last - s.intro)
        talk.start_source = talk.clip_source = "picture"
        if not closed:
            _note(talk, "card end not found")
        elif last - first < s.min_card:
            _note(talk, f"short card ({last - first:.0f} s)")

    def place(self, talk: Talk, floor: float, centre: float, delay: float) -> float:
        """Put the talk start from anchor and card; mark what needs a look.

        Args:
            talk: Talk after the anchor search.
            floor: First position searched.
            centre: Expected position plus delay.
            delay: Delay of the block so far.

        Returns:
            The delay for the next talk of the block.
        """
        s = self.settings
        if talk.anchor < 0:
            talk.talk = centre
            _note(talk, "no anchor (talk start = schedule + delay)")
            return delay
        if talk.kind == "announcement":
            self.card(talk, floor, centre)
        else:
            talk.talk = max(0.0, talk.anchor - s.lead)
            talk.start_source = talk.clip_source = "picture"
        if talk.kind != "announcement" and not set(talk.slot.names()) & set(talk.evidence.split()):
            _note(talk, "anchor by title words only")
        if abs(talk.talk - talk.expected) > s.max_shift:
            _note(talk, f"shift {(talk.talk - talk.expected) / 60:+.1f} min")
        verified = talk.kind == "announcement" and "card end" not in talk.note and "short card" not in talk.note
        return talk.talk - talk.expected if (verified or not talk.note) else delay

    def run(self, slots: list[Slot]) -> list[Talk]:
        """Locate every talk of the timetable.

        Args:
            slots: Timetable lines in order.

        Returns:
            The talks with anchor, card, talk start, clip start and end.
        """
        s = self.settings
        talks: list[Talk] = []
        delay = 0.0
        previous_kind = "break"
        total = sum(1 for slot in slots if slot.kind == "talk")
        for slot in slots:
            if slot.kind != "talk":
                if talks:
                    talks[-1].break_after = True
                previous_kind = slot.kind
                continue
            talk = Talk(slot, self.clock.position(slot.start))
            if self.units is not None:
                self.units.begin(len(talks) + 1, total, slot)
            if previous_kind != "talk":
                delay = 0.0                      # after a break the timetable is the reference
            centre = talk.expected + delay
            # the card of a late talk can still start on time: search from the schedule
            floor = max(0.0, min(talk.expected, centre) - s.before)
            if talks and not talks[-1].note:
                # the previous talk runs at least min_talk; its slides may hold words of this title
                floor = max(floor, talks[-1].talk + s.min_talk)
            self.anchor(talk, floor, min(self.length - 1, centre + s.after))
            delay = self.place(talk, floor, centre, delay)
            talk.delay = talk.talk - talk.expected
            pre_start = talk.card_first if talk.card_first >= 0 else talk.talk
            talk.clip = max(0.0, min(talk.talk, max(pre_start, talk.talk - s.pre)))
            talks.append(talk)
            previous_kind = "talk"
            self.log(f"{slot.start} anchor {hms(talk.anchor) if talk.anchor >= 0 else '-'} ({talk.kind}), "
                     f"card {hms(talk.card_first) if talk.card_first >= 0 else '-'}-"
                     f"{hms(talk.card_last) if talk.card_last >= 0 else '-'}, talk {hms(talk.talk)} "
                     f"{talk.status}{' ' + talk.note if talk.note else ''}")
            if self.units is not None:
                self.units.end(talk)
        for this, nxt in zip(talks, [*talks[1:], None]):
            scheduled = self.clock.position(this.slot.end) + max(0.0, this.delay) + s.tail
            if nxt is not None and not this.break_after:
                this.end = nxt.clip
                this.end_source = nxt.clip_source
            else:
                this.end = min(self.length, scheduled, nxt.clip if nxt else self.length)
            this.end = max(this.end, this.talk + 60)
        return talks


def locate(slots: list[Slot], clock: StreamClock, length: float, frames: Frames, cards: Bounds,
           settings: PictureSettings | None = None,
           log: Callable[[str], None] = lambda line: None, units: Units | None = None) -> list[Talk]:
    """Find anchor, announcement card and talk start of every talk by the picture.

    Args:
        slots: Timetable lines in order (talks and breaks).
        clock: Clock of the stream.
        length: Length of the recording.
        frames: Frame text and class.
        cards: Mechanical card bounds.
        settings: Settings; default :class:`PictureSettings`.
        log: Receives the progress lines.
        units: Receives start and result of every talk, if given.

    Returns:
        The talks in stream order with picture-based boundaries.
    """
    return _Search(clock, length, frames, cards, settings or PictureSettings(), log, units).run(slots)
