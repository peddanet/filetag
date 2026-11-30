"""Tests of the picture search (filetag.split.picture, filetag.split.frames).

Golden data: the runs of ``aicd_split`` v12 on the three rooms of 2026-11-19
(31 talks). ``tests/data/split/room<N>.json`` holds the model answers of that
run (frame classes unchanged; frame texts reduced to the timetable words they
matched, names and titles replaced by invented words), the card bounds the
thumbnails proposed (exact values, recovered from the rounded log lines) and
the result line of every talk from the run log.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from filetag.split.frames import KIND_PROMPT, TEXT_PROMPT, FrameCache, FrameModel, frame_class, ollama_ask
from filetag.split.picture import CardTracker, PictureSettings, Verifier, difference, locate, score, word_hit
from filetag.split.timetable import Slot, StreamClock, hms, parse_hms, parse_timetable

DATA = Path(__file__).parent / "data" / "split"
CLOCK = StreamClock(datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc), "2026-01-01", "UTC")
CLOCK_END = 7800 + 600   # scheduled end of the last invented talk (11:10 = 7800 s) plus tail


def room(number: int) -> dict[str, Any]:
    """Load one golden room.

    Args:
        number: Room 1, 2 or 3.

    Returns:
        The fixture.
    """
    data: dict[str, Any] = json.loads((DATA / f"room{number}.json").read_text(encoding="utf-8"))
    return data


class CachedFrames:
    """Frame answers of the fixture; a question outside it fails the test.

    Attributes:
        texts: Frame texts per second.
        kinds: Frame classes per second.
    """

    def __init__(self, data: dict[str, Any]) -> None:
        """Take the answers.

        Args:
            data: Golden room.
        """
        self.texts = data["frames"]["text"]
        self.kinds = data["frames"]["kind"]

    def text(self, second: float) -> str:
        """Read a cached frame text.

        Args:
            second: Position.

        Returns:
            The text.
        """
        return str(self.texts[str(int(second))])

    def kind(self, second: float) -> str:
        """Read a cached frame class.

        Args:
            second: Position.

        Returns:
            The class.
        """
        return frame_class(self.kinds[str(int(second))])


class LoggedCards:  # pylint: disable=too-few-public-methods
    """Mechanical card proposals as the thumbnails gave them in the v12 run.

    Attributes:
        by_anchor: Proposal per whole anchor second.
    """

    def __init__(self, data: dict[str, Any]) -> None:
        """Index the proposals by anchor.

        Args:
            data: Golden room.
        """
        self.by_anchor: dict[int, tuple[float, float]] = {}
        for row in data["expected"]:
            if row["slot"] in data["proposals"]:
                first, last = data["proposals"][row["slot"]]
                self.by_anchor[int(parse_hms(row["anchor"]))] = (float(first), float(last))

    def bounds(self, anchor: float, earliest: float, latest: float) -> tuple[float, float, bool]:
        """Return the logged proposal.

        Args:
            anchor: Anchor position.
            earliest: Lower limit.
            latest: Upper limit.

        Returns:
            First, last and True.
        """
        first, last = self.by_anchor[int(anchor)]
        assert earliest <= first <= last <= latest
        return first, last, True


@pytest.mark.parametrize("number", [1, 2, 3])
def test_golden_rooms_reproduce_anchor_card_and_start(number: int) -> None:
    """All 31 talks get the anchor, card bounds, start and status of the v12 run.

    Args:
        number: Room.
    """
    data = room(number)
    start = datetime.strptime(data["stream_start_utc"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    log: list[str] = []
    talks = locate(parse_timetable(data["timetable"]), StreamClock(start, data["day"]), parse_hms(data["length"]),
                   CachedFrames(data), LoggedCards(data), PictureSettings(), log.append)
    assert len(talks) == len(data["expected"])
    for talk, want in zip(talks, data["expected"]):
        got = {"slot": talk.slot.start, "expected": hms(talk.expected), "anchor": hms(talk.anchor),
               "kind": talk.kind, "card_first": hms(talk.card_first), "card_last": hms(talk.card_last),
               "talk": hms(talk.talk), "status": talk.status, "note": talk.note}
        assert got == want
    assert all(a.end <= b.clip or a.break_after for a, b in zip(talks, talks[1:]))
    assert any("the model verifies" in line for line in log)


def test_word_hit_and_score() -> None:
    """Reading errors up to a ratio of 0.8 count; name and title parts combine."""
    assert word_hit("lovelace", ["lovelac"]) > 0.8
    assert word_hit("abc", ["xyz"]) == 0.0
    assert word_hit("abc", ["abcdefgh"]) == 0.0
    slot = Slot("10:00", "10:30", "Ada Lovelace (Org)", "Analytical Engines and Notes")
    assert score(slot, "") == (0.0, "")
    assert score(slot, "Ada Lovelace") == (1.0, "ada lovelace")
    value, words = score(slot, "LOVELACE analytical engines")
    assert value == pytest.approx(0.6 * 0.5 + 0.6 * 2 / 3) and words == "lovelace analytical engines"
    assert score(Slot("1:00", "1:30", "", ""), "text")[0] == 0.0


def test_stop_words_of_v12_never_count() -> None:
    """Words of the v12 stop list (here "ohne") are no title words."""
    slot = Slot("10:00", "10:30", "X", "Sichtbar ohne Website")
    assert slot.title_words() == ["sichtbar", "website"]


def test_difference() -> None:
    """Mean pixel difference; unequal or empty thumbnails differ completely."""
    assert difference(b"\x00\x10", b"\x00\x00") == 8.0
    assert difference(b"", b"") == 255.0
    assert difference(b"\x00", b"\x00\x00") == 255.0


def card_film(card: range, alternate: frozenset[int] = frozenset()) -> Callable[[float], bytes]:
    """Thumbnails of a film: the card in ``card`` (whole seconds), else another picture.

    Args:
        card: Seconds that show the card.
        alternate: Seconds inside the card that show a sponsor slide.

    Returns:
        A thumbnail source.
    """
    def grab(second: float) -> bytes:
        """Cut a thumbnail.

        Args:
            second: Position.

        Returns:
            Eight grey pixels.
        """
        whole = int(second)
        return b"\x80" * 8 if whole in card and whole not in alternate else b"\x10" * 8
    return grab


def test_card_tracker_bisects_both_ends_and_bridges_gaps() -> None:
    """Start and end are found to the second; an interruption shorter than the gap is bridged."""
    tracker = CardTracker(card_film(range(100, 400), frozenset(range(200, 230))), 1000, PictureSettings())
    first, last, closed = tracker.bounds(150, 0, 900)
    assert (int(first), int(last), closed) == (100, 399, True)
    assert tracker.bounds(150, 140, 900)[0] == 150
    first, last, closed = tracker.bounds(150, 0, 300)
    assert (closed, last) == (False, 300)


class ClassFrames:
    """Frame classes from a set of card seconds.

    Attributes:
        card: Seconds that show the card.
    """

    def __init__(self, card: set[int]) -> None:
        """Store the card seconds.

        Args:
            card: Seconds that show the card.
        """
        self.card = card

    def text(self, second: float) -> str:
        """No text anywhere.

        Args:
            second: Position.

        Returns:
            ``NONE``.
        """
        del second
        return "NONE"

    def kind(self, second: float) -> str:
        """Card or stage.

        Args:
            second: Position.

        Returns:
            The class.
        """
        return "announcement" if int(second) in self.card else "stage"


def test_verifier_end_and_first() -> None:
    """The model corrects proposals in both directions and ignores short interruptions."""
    card = set(range(100, 400)) - set(range(200, 215))
    check = Verifier(ClassFrames(card), 1000, PictureSettings(), lambda line: None)
    assert int(check.end(150, 100, 900)[0]) == 399                # proposal too early
    assert int(check.end(420, 100, 900)[0]) == 399                # proposal after the card
    assert check.end(950, 900, 990) == (950, False)               # no card near the proposal
    assert int(check.first(130, 0)) == 100                        # proposal inside: walk back
    assert int(check.first(60, 0)) == 100                         # proposal before: walk forward
    assert check.first(300, 250) == 255                           # card reaches the limit
    assert check.first(700, 0) == 700                             # nothing found within 2 x gap
    assert check.card(-5) is False and check.card(5000) is False


def test_verifier_end_not_reached() -> None:
    """A card that lasts past the window is reported as open."""
    check = Verifier(ClassFrames(set(range(0, 1000))), 1000, PictureSettings(), lambda line: None)
    last, closed = check.end(100, 0, 300)
    assert not closed and last <= 300


class ScriptedFrames:
    """Texts and classes per second for a small invented stream.

    Attributes:
        texts: Text per whole second.
        kinds: Class per whole second.
    """

    def __init__(self, texts: dict[int, str], kinds: dict[int, str]) -> None:
        """Store the script.

        Args:
            texts: Text per whole second.
            kinds: Class per whole second.
        """
        self.texts = texts
        self.kinds = kinds

    def text(self, second: float) -> str:
        """Read the scripted text.

        Args:
            second: Position.

        Returns:
            The text or ``NONE``.
        """
        return self.texts.get(int(second), "NONE")

    def kind(self, second: float) -> str:
        """Read the scripted class.

        Args:
            second: Position.

        Returns:
            The class, ``stage`` by default.
        """
        return self.kinds.get(int(second), "stage")


class NoCards:  # pylint: disable=too-few-public-methods
    """Card source that must not be used."""

    def bounds(self, anchor: float, earliest: float, latest: float) -> tuple[float, float, bool]:
        """Fail.

        Args:
            anchor: Anchor.
            earliest: Lower limit.
            latest: Upper limit.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError(f"no card expected ({anchor}, {earliest}, {latest})")


def test_locate_without_cards_uses_names_and_schedule() -> None:
    """A name on a slide anchors the talk; title words without card or name do not."""
    slots = [Slot("09:10", "09:40", "Ada Lovelace", "Analytical Engines"),
             Slot("09:40", "10:00", "", "Break", "break"),
             Slot("10:00", "10:30", "Cid Gamma", "Nothing Visible"),
             Slot("10:40", "11:10", "Dan Delta", "Quantum Widgets Galore")]
    texts = {585: "Ada Lovelace", 5850: "quantum widgets galore"}
    talks = locate(slots, CLOCK, 3 * 3600, ScriptedFrames(texts, {585: "slide", 5850: "slide"}), NoCards())
    assert len(talks) == 3
    ada, cid, dan = talks[0], talks[1], talks[2]
    assert (ada.anchor, ada.kind, ada.talk, ada.status) == (585, "slide", 540, "ok")
    assert ada.break_after and ada.end <= cid.clip
    assert cid.anchor == -1 and cid.talk == cid.expected and "no anchor" in cid.note
    assert dan.anchor == -1 and dan.talk == dan.expected and "no anchor" in dan.note
    assert dan.end == min(3 * 3600, CLOCK_END)


class OpenCards:  # pylint: disable=too-few-public-methods
    """Short card for early anchors, open card for late ones."""

    def bounds(self, anchor: float, earliest: float, latest: float) -> tuple[float, float, bool]:
        """Propose bounds.

        Args:
            anchor: Anchor.
            earliest: Lower limit.
            latest: Upper limit.

        Returns:
            Short closed card before 1000 s, else an open card of 300 s.
        """
        assert earliest <= anchor <= latest
        return (anchor, anchor + 10, True) if anchor < 1000 else (anchor, anchor + 300, False)


def test_locate_marks_open_and_short_cards_and_shifts() -> None:
    """Open cards, short cards and far shifts are CHECK."""
    slots = [Slot("09:10", "09:40", "Ada Lovelace", "Engines"), Slot("10:30", "11:00", "Bea Beta", "Other")]
    card = set(range(585, 596)) | set(range(5850, 6200))
    frames = ScriptedFrames({585: "Ada Lovelace", 5850: "Bea Beta"},
                            {second: "announcement" for second in card})
    talks = locate(slots, CLOCK, 3 * 3600, frames, OpenCards())
    assert "short card" in talks[0].note
    assert "card end not found" in talks[1].note and "shift" in talks[1].note


class FakeClient:  # pylint: disable=too-few-public-methods
    """Ollama stand-in that records the requests.

    Attributes:
        calls: Model, prompt, options, image and think switch of every request.
    """

    def __init__(self) -> None:
        """Start without requests."""
        self.calls: list[tuple[Any, ...]] = []

    def generate(self, model: str, prompt: str, options: dict[str, int | float],
                 image: str | None = None, think: bool | None = None,
                 schema: dict[str, Any] | None = None) -> dict[str, Any]:
        """Answer with a class or a text.

        Args:
            model: Model.
            prompt: Prompt.
            options: Options.
            image: Image.
            think: Thinking switch.
            schema: Schema.

        Returns:
            The answer.
        """
        assert schema is None
        self.calls.append((model, prompt, options, image, think))
        return {"response": "<think>hmm</think> Announcement" if prompt == KIND_PROMPT else "SLIDE TEXT"}


def test_frame_model_asks_once_and_caches(tmp_path: Path) -> None:
    """Answers are cached per model; thinking is switched off only for thinking models.

    Args:
        tmp_path: Test folder.
    """
    cache = FrameCache(tmp_path / "frames.json")
    client = FakeClient()
    frames = FrameModel("m1", cache, lambda second: b"jpeg", ollama_ask(client, "m1", True))
    assert frames.kind(12.7) == "announcement" and frames.kind(12.2) == "announcement"
    assert frames.text(12) == "SLIDE TEXT"
    assert frames.asked == 2 and len(client.calls) == 2
    assert client.calls[0][4] is False and client.calls[1][1] == TEXT_PROMPT
    cache.save()
    cache.save()
    again = FrameCache(tmp_path / "frames.json")
    assert again.get("m1", "kind", 12) == "Announcement" and again.get("m2", "kind", 12) is None
    plain = ollama_ask(client, "m2", False)
    assert plain("p", b"x", 5) == "SLIDE TEXT" and client.calls[-1][4] is None


def test_frame_model_saves_every_twenty_answers(tmp_path: Path) -> None:
    """A long run keeps its answers when it stops halfway.

    Args:
        tmp_path: Test folder.
    """
    cache = FrameCache(tmp_path / "frames.json")
    frames = FrameModel("m", cache, lambda second: b"", lambda prompt, jpeg, limit: "other")
    for second in range(20):
        frames.kind(second)
    assert (tmp_path / "frames.json").exists() and not cache.dirty


def test_import_prototype_and_bad_cache(tmp_path: Path) -> None:
    """Prototype answers are taken over with the model name; existing answers stay.

    Args:
        tmp_path: Test folder.
    """
    old = tmp_path / "work"
    old.mkdir()
    (old / "ocr.json").write_text(json.dumps({"10": "TEXT", "20": "MORE"}), encoding="utf-8")
    (old / "kind.json").write_text(json.dumps({"10": "slide"}), encoding="utf-8")
    cache = FrameCache(tmp_path / "frames.json")
    cache.put("m", "text", 10, "KEEP")
    assert cache.import_prototype(old, "m") == (1, 1)
    assert cache.get("m", "text", 10) == "KEEP" and cache.get("m", "kind", 10) == "slide"
    with pytest.raises(FileNotFoundError):
        cache.import_prototype(tmp_path / "missing", "m")
    (tmp_path / "bad.json").write_text("[1]", encoding="utf-8")
    with pytest.raises(ValueError):
        FrameCache(tmp_path / "bad.json")


def test_frame_class() -> None:
    """Free answers are read as one of four classes."""
    assert frame_class("A Slide.") == "slide"
    assert frame_class("stage") == "stage"
    assert frame_class("unclear") == "other"
