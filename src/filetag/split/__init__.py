"""Split a long recording along a timetable into typed pieces (conference segmentation).

A side function of filetag next to the analysis: it neither changes nor
needs the database, the worker protocol or the analysis path. This package
holds the logic ported from the prototype ``aicd_split`` v12 (verified on
three conference rooms, 31 talks); the media access lives in
:mod:`filetag.worker.media`, the worker action ``filetag-worker segment``
runs it on the host of the recording. The command ``filetag split`` follows.

Modules:

* :mod:`filetag.split.timetable` - timetable CSV, clock time to stream position
* :mod:`filetag.split.frames` - frame text and class from the model, cached per recording
* :mod:`filetag.split.picture` - announcement cards and picture-based talk starts
* :mod:`filetag.split.sound` - silences and talk boundaries from loudness values
* :mod:`filetag.split.fixes` - boundaries set by hand (``fixes.csv``)
* :mod:`filetag.split.pieces` - the files that cover the whole stream
* :mod:`filetag.split.plan` - the whole planning of one recording
* :mod:`filetag.split.cutter` - cutting; superseded files move to ``geloescht``
"""
from filetag.split.fixes import Fix, apply_fixes, parse_fixes
from filetag.split.pieces import Piece, Talk, plan_pieces, pieces_csv, safe, talk_stem
from filetag.split.sound import SoundSettings, by_sound, is_silent, mark_silent_pre, silences
from filetag.split.timetable import Slot, StreamClock, hms, parse_hms, parse_timetable, read_timetable

__all__ = ["Fix", "Piece", "Slot", "SoundSettings", "StreamClock", "Talk", "apply_fixes",
           "by_sound", "hms", "is_silent", "mark_silent_pre", "parse_fixes", "parse_hms",
           "parse_timetable", "pieces_csv", "plan_pieces", "read_timetable", "safe", "silences",
           "talk_stem"]
