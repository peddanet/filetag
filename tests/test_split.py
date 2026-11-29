"""Tests of the segmentation logic (filetag.split), with the room-3 result as golden data.

The golden data is the final cut of AI Coding Days 2026 room 3 confirmed by
the owner (handover "Conference recording segmentation" v2, chapter 7, with
the corrections of 2026-11-28). Speakers and titles are replaced by invented
ones; times, kinds and the order are the real ones.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import pytest

from filetag.split import (Fix, SoundSettings, StreamClock, Talk, apply_fixes, by_sound, hms,
                           is_silent, mark_silent_pre, parse_fixes, parse_hms, parse_timetable,
                           pieces_csv, plan_pieces, read_timetable, safe, silences, talk_stem)
from filetag.split.pieces import Piece
from filetag.split.timetable import Slot, tokens

ROOM3_TIMETABLE = """start;end;speaker;title;kind
09:30;09:55;Ada Alpha (Org One);Opening Keynote;talk
10:05;10:30;Bea Beta (Org Two);Second Talk;talk
10:30;11:00;;Coffee;break
11:00;11:25;Cid Gamma;Third Talk;talk
11:35;12:00;Dan Delta (D GmbH), Eve Eps (E AG);Fourth Talk;talk
12:10;12:35;Fay Zeta (Z GmbH);Fifth Talk;talk
12:45;13:10;Gus Eta (Eta);Sixth Talk;talk
13:10;14:25;;Lunch;break
14:25;14:50;Hal Theta (Theta GmbH);Seventh Talk;talk
15:00;15:25;Ida Iota (Iota);Eighth Talk;talk
15:35;16:00;Jon Kappa (Kappa);Ninth Talk;talk
16:10;16:35;Kim Lambda (lambda);Tenth Talk;talk
16:35;17:00;;Coffee;break
17:00;18:00;Superpanel;Closing Superpanel;talk
"""

# final fixes of room 3 (owner's file fixes_raum3_final_2026-11-25.csv)
ROOM3_FIXES = """14:25;clip;4:51:20
14:25;part;4:51:20;Vorinterview
14:25;part;5:08:28;Anmoderation
14:25;start;5:10:52
14:25;end;5:41:13
15:00;clip;5:41:13
15:00;start;5:42:50
15:00;end;6:09:03
15:35;clip;6:09:03
15:35;part;6:09:03;Vorinterview
15:35;start;6:17:36
17:00;clip;7:50:23
17:00;part;7:50:23;Speakervoting
17:00;part;8:00:10;Dank_und_Preisverleihung
17:00;start;8:12:33
17:00;end;9:10:56
"""

# boundaries found by picture and sound before the fixes: (clip, talk, end, pre_silent)
ROOM3_SOUND = {
    "09:30": ("0:11:30", "0:25:08", "0:56:40", False),
    "10:05": ("0:56:40", "1:03:54", "1:31:17", True),
    "11:00": ("1:46:46", "1:46:46", "2:15:42", False),
    "11:35": ("2:15:42", "2:18:56", "2:52:02", True),
    "12:10": ("2:52:02", "2:57:52", "3:24:32", True),
    "12:45": ("3:24:32", "3:30:53", "3:51:38", True),
    "14:25": ("5:13:04", "5:13:04", "5:41:13", False),
    "15:00": ("5:41:13", "5:43:00", "6:12:02", False),
    "15:35": ("6:12:02", "6:12:23", "6:47:31", False),
    "16:10": ("6:47:31", "6:52:13", "7:15:10", True),
    "17:00": ("7:34:43", "7:49:45", "9:11:14", False),
}

# expected pieces: start, end, clock in the name, end of the name
ROOM3_PIECES = [
    ("0:00:00", "0:11:30", "0916", "_Streambeginn.mp4"),
    ("0:11:30", "0:25:08", "0930", "_0-Vorprogramm.mp4"),
    ("0:25:08", "0:56:40", "0930", "_1-Vortrag.mp4"),
    ("0:56:40", "1:03:54", "1013", "_Pause.mp4"),
    ("1:03:54", "1:31:17", "1005", "_1-Vortrag.mp4"),
    ("1:31:17", "1:46:46", "1047", "_Pause.mp4"),
    ("1:46:46", "2:15:42", "1100", "_1-Vortrag.mp4"),
    ("2:15:42", "2:18:56", "1132", "_Pause.mp4"),
    ("2:18:56", "2:52:02", "1135", "_1-Vortrag.mp4"),
    ("2:52:02", "2:57:52", "1208", "_Pause.mp4"),
    ("2:57:52", "3:24:32", "1210", "_1-Vortrag.mp4"),
    ("3:24:32", "3:30:53", "1241", "_Pause.mp4"),
    ("3:30:53", "3:51:38", "1245", "_1-Vortrag.mp4"),
    ("3:51:38", "4:51:20", "1308", "_Pause.mp4"),
    ("4:51:20", "5:08:28", "1425", "_0a-Vorinterview.mp4"),
    ("5:08:28", "5:10:52", "1425", "_0b-Anmoderation.mp4"),
    ("5:10:52", "5:41:13", "1425", "_1-Vortrag.mp4"),
    ("5:41:13", "5:42:50", "1500", "_0-Vorprogramm.mp4"),
    ("5:42:50", "6:09:03", "1500", "_1-Vortrag.mp4"),
    ("6:09:03", "6:17:36", "1535", "_0-Vorinterview.mp4"),          # correction 2
    ("6:17:36", "6:47:31", "1535", "_1-Vortrag.mp4"),
    ("6:47:31", "6:52:13", "1604", "_Pause.mp4"),
    ("6:52:13", "7:15:10", "1610", "_1-Vortrag.mp4"),
    ("7:15:10", "7:50:23", "1631", "_Pause.mp4"),
    ("7:50:23", "8:00:10", "1700", "_0a-Speakervoting.mp4"),
    ("8:00:10", "8:12:33", "1700", "_0b-Dank_und_Preisverleihung.mp4"),
    ("8:12:33", "9:11:14", "1700", "_1-Vortrag.mp4"),                # W-4: 18 s attached
]
LENGTH = parse_hms("9:11:14")
CLOCK = StreamClock(datetime(2026, 11, 19, 8, 16, 35, tzinfo=timezone.utc), "2026-11-19")


def room3_talks() -> list[Talk]:
    """Build the talks of room 3 as picture and sound left them.

    Returns:
        Talks with the boundaries before the fixes.
    """
    slots = parse_timetable(ROOM3_TIMETABLE)
    talks: list[Talk] = []
    for slot in slots:
        if slot.kind == "break":
            talks[-1].break_after = True
            continue
        clip, talk, end, silent = ROOM3_SOUND[slot.start]
        talks.append(Talk(slot, CLOCK.position(slot.start), parse_hms(talk), parse_hms(clip),
                          parse_hms(end), pre_silent=silent))
    return talks


def test_room3_golden_pieces() -> None:
    """Fixes plus pieces reproduce the owner's confirmed cut of room 3 with W-4."""
    talks = room3_talks()
    log: list[str] = []
    apply_fixes(talks, parse_fixes(ROOM3_FIXES, log.append), log.append)
    assert len(log) == 16 and not any("ignored" in line for line in log)
    pieces = plan_pieces(talks, LENGTH, CLOCK.clock_of, "AICD2026")
    got = [(hms(p.start), hms(p.end), p.name) for p in pieces]
    assert len(got) == len(ROOM3_PIECES) == 27
    for (start, end, name), (want_start, want_end, clock, tail) in zip(got, ROOM3_PIECES):
        assert (start, end) == (want_start, want_end), name
        assert name.startswith(f"AICD2026_{clock}_") and name.endswith(tail), name
    assert all(a.end == b.start for a, b in zip(pieces, pieces[1:]))
    assert pieces[0].start == 0 and pieces[-1].end == LENGTH
    assert pieces_csv(pieces).splitlines()[1] == "0:00:00;0:11:30;11.5;AICD2026_0916_Streambeginn.mp4"


def test_short_remainders_are_attached_never_dropped() -> None:
    """W-4: short fillers and parts join the previous piece, at the start the next one."""
    slot = Slot("10:00", "10:30", "A B", "Talk")
    talk = Talk(slot, talk=100.0, clip=90.0, end=500.0, parts=[(95.0, "Vorinterview")])
    pieces = plan_pieces([talk], 510.0, lambda pos: "1000", "EV")
    assert [(p.start, p.end, p.kind) for p in pieces] == [(0.0, 100.0, "filler"),
                                                          (100.0, 510.0, "talk")]
    assert pieces[0].name == "EV_1000_Streambeginn.mp4"
    early = Talk(slot, talk=10.0, clip=10.0, end=500.0)
    pieces = plan_pieces([early], 600.0, lambda pos: "1000", "EV")
    assert [(p.start, p.end) for p in pieces] == [(0.0, 500.0), (500.0, 600.0)]
    assert plan_pieces([], 15.0, lambda pos: "0900", "EV")[0].end == 15.0
    assert not plan_pieces([], 0.0, lambda pos: "0900", "EV")


def test_part_labels_and_letters() -> None:
    """One part is _0-Label; several are _0a, _0b; parts outside clip..start are ignored."""
    slot = Slot("10:00", "10:30", "A B", "Talk")
    one = Talk(slot, talk=200.0, clip=100.0, end=900.0, parts=[(100.0, "Vorinterview")])
    names = [p.name for p in plan_pieces([one], 900.0, lambda pos: "1000", "EV")]
    assert names[1].endswith("_0-Vorinterview.mp4")
    two = Talk(slot, talk=300.0, clip=100.0, end=900.0,
               parts=[(150.0, "Anmoderation"), (50.0, "Outside")])
    names = [p.name for p in plan_pieces([two], 900.0, lambda pos: "1000", "EV")]
    assert names[1].endswith("_0a-Vorprogramm.mp4") and names[2].endswith("_0b-Anmoderation.mp4")
    assert talk_stem("EV", Slot("09:30", "x", "Dörte Ä (Org)", "Hello, World!")) == \
        "EV_0930_Dorte_A_Hello_World"
    assert safe("x" * 80) == "x" * 60


def test_silent_pre_programme_joins_the_pause() -> None:
    """G5: a silent pre-talk stretch becomes part of the pause, unless it has parts."""
    slot = Slot("10:00", "10:30", "A", "T")
    talks = [Talk(slot, talk=300.0, clip=100.0, end=900.0),
             Talk(Slot("10:40", "11:00", "B", "U"), talk=1000.0, clip=900.0, end=1500.0,
                  parts=[(900.0, "Vorinterview")])]
    mark_silent_pre(talks, lambda lo, hi: [-70.0] * int(hi - lo))
    assert talks[0].pre_silent and not talks[1].pre_silent
    names = [p.name for p in plan_pieces(talks, 1500.0, lambda pos: "1000", "EV")]
    assert names[0].endswith("_Streambeginn.mp4") and names[1].endswith("_1-Vortrag.mp4")
    assert is_silent([-70.0, -70.0, -30.0, -70.0, -70.0, -70.0])     # one loud second: still quiet
    assert not is_silent([-70.0] + [-30.0] * 5 + [-70.0])
    assert is_silent([-60.0, -60.0]) and not is_silent([])


def test_fixes_parser_reports_bad_lines() -> None:
    """Comments and empty lines are skipped; unknown kinds, times and labels are logged."""
    log: list[str] = []
    fixes = parse_fixes("# comment\n\n10:00;start;0:10:00\n10:00;part;0:05:00\n"
                        "10:00;move;0:01:00\n10:00;end;soon\n10:00;part;0:06:00;bad label\n",
                        log.append)
    assert fixes == [Fix("10:00", "start", 600.0), Fix("10:00", "part", 300.0, "Vorprogramm")]
    assert len(log) == 3 and all("ignored" in line for line in log)
    talk = Talk(Slot("10:00", "10:30", "A", "T"), talk=700.0, clip=650.0, end=900.0)
    log.clear()
    apply_fixes([talk], [*fixes, Fix("11:00", "end", 5.0), Fix("10:00", "end", 950.0),
                         Fix("10:00", "clip", 200.0)], log.append)
    assert (talk.talk, talk.end, talk.clip, talk.parts) == (600.0, 950.0, 200.0,
                                                            [(300.0, "Vorprogramm")])
    assert talk.note == "set by hand" and "no talk at 11:00" in log[2]


def test_timetable_and_clock(tmp_path: Path) -> None:
    """The CSV is checked; clock time and position convert both ways in local time.

    Args:
        tmp_path: Temporary folder.
    """
    path = tmp_path / "t.csv"
    path.write_text(ROOM3_TIMETABLE, encoding="utf-8")
    slots = read_timetable(path)
    assert len(slots) == 14 and slots[2].kind == "break"
    assert slots[3].names() == ["cid", "gamma"] and slots[0].title_words() == ["opening", "keynote"]
    assert CLOCK.position("09:30") == 805.0 and CLOCK.clock_of(0.0) == "0916"
    assert StreamClock(datetime(2026, 7, 1, 7, 0), "2026-07-01").position("09:00") == 0.0
    assert tokens("Jörg, AI!") == ["jorg", "ai"]
    for bad in ("start;end;title\n", "start;end;speaker;title\n9.30;10:00;a;b\n",
                "start;end;speaker;title;kind\n09:30;10:00;a;b;lunch\n"):
        with pytest.raises(ValueError):
            parse_timetable(bad)
    with pytest.raises(ValueError):
        parse_hms("1:2:3:4")
    assert parse_hms("05:30") == 330.0 and hms(-3) == "0:00:00"


def test_silences_thresholds() -> None:
    """Silences are measured against the speech level; no speech means one quiet window."""
    speech = [-20.0] * 20 + [-50.0] * 40 + [-20.0] * 20
    assert silences(speech, 100.0, 15.0) == [(110.0, 130.0)]
    assert not silences(speech, 100.0, 25.0)
    assert silences([-60.0] * 10, 0.0, 1.0) == [(0.0, 5.0)]
    assert not silences([], 0.0, 1.0)


def levels_from(profile: list[tuple[float, float, float]],
                step: float = 0.5) -> Callable[[float, float], list[float]]:
    """Build a loudness source from ``(from, to, dBFS)`` stretches.

    Args:
        profile: Stretches of constant loudness; elsewhere speech at -20 dBFS.
        step: Seconds per value.

    Returns:
        A function ``(lo, hi) -> values``.
    """
    def levels(lo: float, hi: float) -> list[float]:
        """Return the values of a window.

        Args:
            lo: Window start.
            hi: Window end.

        Returns:
            One value per step.
        """
        values = []
        pos = lo
        while pos < hi:
            value = -20.0
            for begin, end, level in profile:
                if begin <= pos < end:
                    value = level
            values.append(value)
            pos += step
        return values
    return levels


def test_by_sound_moves_boundaries_into_pauses() -> None:
    """Starts move to the end of the pause before a talk, ends to the first long pause after it."""
    s1, s2 = Slot("10:00", "10:30", "A", "T"), Slot("10:35", "11:00", "B", "U")
    talks = [Talk(s1, expected=600.0, talk=620.0, clip=500.0),
             Talk(s2, expected=2700.0, talk=2760.0, clip=2600.0)]
    levels = levels_from([(560.0, 600.0, -60.0), (2500.0, 2560.0, -60.0),
                          (2650.0, 2700.0, -60.0)])
    log: list[str] = []
    by_sound(talks, levels, 4000.0, lambda talk: talk.expected + 1500.0, SoundSettings(), log.append)
    assert talks[0].talk == 598.0 and talks[1].talk == 2698.0
    assert talks[0].end == 2502.0 and talks[1].clip == 2502.0
    assert talks[1].end == 4000.0 and "no silence after talk" in talks[1].note
    assert any("end by sound" in line for line in log)


def test_by_sound_without_any_pause_keeps_the_picture() -> None:
    """Without quiet stretches the start stays, the next start follows the previous end."""
    s1, s2 = Slot("10:00", "10:30", "A", "T"), Slot("10:35", "11:00", "B", "U")
    talks = [Talk(s1, expected=600.0, talk=620.0, clip=500.0),
             Talk(s2, expected=1700.0, talk=1800.0, clip=1700.0)]
    # a 10-s pause is too short for a start (15 s) but ends a talk (fallback 8 s)
    levels = levels_from([(1530.0, 1540.0, -60.0)])
    by_sound(talks, levels, 4000.0, lambda talk: talk.expected + 1500.0)
    assert talks[0].talk == 620.0 and "no silence before talk" in talks[0].note
    assert talks[0].end == 1532.0 and "end at 20 dB/8 s" in talks[0].note
    assert "start = end of previous talk" in talks[1].note
    assert talks[1].talk == talks[0].end == talks[1].clip
    assert Talk(s1).status == "ok" and talks[0].status == "CHECK"


def test_piece_dataclass_defaults() -> None:
    """A piece keeps its metadata."""
    piece = Piece(0.0, 1.0, "n.mp4", "t", "a", "talk")
    assert (piece.title, piece.artist, piece.kind) == ("t", "a", "talk")
