"""Coarse kind of a file, which decides the analysis module later."""
from __future__ import annotations

import mimetypes
import os

KINDS = ("video", "image", "audio", "document", "other")

# Extensions whose MIME type differs between Python 3.12, 3.13 and 3.14 or
# is missing in the built-in table of the standard library (compared on
# 2026-11-18). They are pinned here to the values of Python 3.14, so the
# database gets the same type on every machine. The system tables
# (/etc/mime.types) are not read for the same reason.
PINNED = {
    ".mkv": "video/matroska", ".m4v": "video/x-m4v", ".avi": "video/vnd.avi",
    ".wmv": "video/x-ms-wmv", ".flv": "video/x-flv", ".ogv": "video/ogg",
    ".ts": "video/mp2t", ".mts": "video/mp2t", ".m2ts": "video/mp2t",
    ".m4a": "audio/mp4", ".flac": "audio/flac", ".wav": "audio/vnd.wave",
    ".ogg": "audio/ogg", ".oga": "audio/ogg", ".wma": "audio/x-ms-wma",
    ".md": "text/markdown", ".rtf": "text/rtf", ".epub": "application/epub+zip",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".7z": "application/x-7z-compressed", ".rar": "application/vnd.rar",
}
# Extensions shared by MPEG transport streams and TypeScript source files.
# A file with one of them counts as video only when its content starts like a
# transport stream (see ``is_transport_stream``); otherwise it is TypeScript.
AMBIGUOUS_TS = frozenset({".ts", ".mts"})
TYPESCRIPT = "text/x-typescript"
SYNC_BYTE = 0x47
DOCUMENT_TYPES = ("application/pdf", "application/epub+zip", "application/msword",
                  "application/vnd.oasis.opendocument.text",
                  "application/vnd.openxmlformats-officedocument.wordprocessingml.document")


def is_transport_stream(path: str) -> bool:
    """Tell an MPEG transport stream from other content by its first packets.

    A transport stream has the sync byte 0x47 every 188 bytes; the BDAV
    variant (``.m2ts``, AVCHD ``.mts``) puts a 4-byte time code before each
    packet, so the sync byte comes every 192 bytes from offset 4. Three
    packets are checked; a file holding fewer than two packets is no stream.

    Args:
        path: File to read.

    Returns:
        True when the first packets carry the sync byte.

    Raises:
        OSError: The file cannot be read.
    """
    with open(path, "rb") as source:
        head = source.read(3 * 192 + 4)
    for start, step in ((0, 188), (4, 192)):
        offsets = [o for o in range(start, start + 3 * step, step) if o < len(head)]
        if len(offsets) >= 2 and all(head[o] == SYNC_BYTE for o in offsets):
            return True
    return False


class KindClassifier:
    """Maps a file name to a MIME type and one of ``KINDS``.

    The extension decides; only for the extensions in ``AMBIGUOUS_TS`` the
    first bytes of an existing file are read (transport stream or
    TypeScript).

    Attributes:
        table: MIME table of the standard library without system files.
    """

    def __init__(self) -> None:
        """Load the built-in MIME table and override it with ``PINNED``."""
        self.table = mimetypes.MimeTypes(filenames=())
        for ext, mime in PINNED.items():
            self.table.add_type(mime, ext)

    def classify(self, name: str) -> tuple[str, str | None]:
        """Classify a file name.

        Args:
            name: File name or path.

        Returns:
            ``(kind, mime)``; ``mime`` is None for an unknown extension.
        """
        mime, _ = self.table.guess_type(name.lower(), strict=False)
        if mime is None:
            return "other", None
        if os.path.splitext(name)[1].lower() in AMBIGUOUS_TS and os.path.isfile(name):
            try:
                if not is_transport_stream(name):
                    return "document", TYPESCRIPT
            except OSError:
                pass  # unreadable: the extension decides, as before
        major = mime.split("/", 1)[0]
        if major in ("video", "image", "audio"):
            return major, mime
        if major == "text" or mime in DOCUMENT_TYPES:
            return "document", mime
        return "other", mime
