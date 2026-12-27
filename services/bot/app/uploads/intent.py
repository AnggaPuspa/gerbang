"""Tiny text matcher: does a message ask to save an earlier attachment?"""
from __future__ import annotations

import re

_VERB = r"(?:simpan\w*|up|upload\w*|unggah\w*|taruh\w*|masukin|masukkan|tambah\w*)"
_TARGET = r"(?:drive|folder|courses|notes|dokumen)"
_REF = r"(?:foto|file|dokumen|pdf|gambar|lampiran)\s+(?:tadi|barusan|itu|tersebut|yang\s+tadi)"

_RE = re.compile(
    rf"\b{_VERB}\b.*\b{_TARGET}\b|\b{_VERB}\b.*\b{_REF}\b|\b{_REF}\b.*\b{_VERB}\b"
    rf"|\b{_REF}\b.*\b{_TARGET}\b|\b(?:isi|baca|bacain)\w*\b.*\b{_REF}\b",
    re.IGNORECASE | re.DOTALL,
)
_MAX_LEN = 400
_FILE_WORD = re.compile(
    r"\b(?:file|berkas|dokumen|lampiran|foto|gambar|pdf|tadi|barusan|attachment)\b", re.IGNORECASE
)


def is_upload_intent(text: str | None) -> bool:
    """True when ``text`` looks like 'simpan foto tadi ke Drive'. Cheap, no I/O."""
    if not text or len(text) > _MAX_LEN:
        return False
    return _RE.search(text) is not None


_DRIVE_PHRASE = re.compile(
    r"\b(?:(?:simpan\w*|up|upload\w*|unggah\w*|taruh\w*|masukin|masukkan)\s+(?:\S+\s+){0,3}?"
    r"(?:ke|di)\s+(?:drive|folder)|ke\s+drive)\b",
    re.IGNORECASE,
)
_SUBMIT_WORD = re.compile(r"\b(?:kumpul\w*|ngumpul\w*|submit\w*|setor\w*|upload\w*|unggah\w*)\b", re.IGNORECASE)


def has_drive_phrase(text: str | None) -> bool:
    """True when ``text`` asks to put a file in Drive ('simpan ke drive', 'up ke folder')."""
    return bool(text) and _DRIVE_PHRASE.search(text) is not None


def is_submit_only(caption: str | None) -> bool:
    """A submit caption (kumpul, submit, upload...) without a Drive phrase: the LMS flow."""
    return bool(caption) and _SUBMIT_WORD.search(caption) is not None and not has_drive_phrase(caption)


def mentions_attachment(text: str | None, name: str = "") -> bool:
    """True when ``text`` points at the remembered file ('file tadi', or its name). Cheap, no I/O."""
    if not text or len(text) > _MAX_LEN:
        return False
    if _FILE_WORD.search(text):
        return True
    stem = (name or "").rsplit(".", 1)[0].strip().lower()
    return len(stem) >= 3 and stem in text.lower()
