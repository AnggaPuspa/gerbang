"""Clean LMS course names: strip class labels, codes and semester text. Pure, never raises.

Adapted from gerbang-bot app/lms/course_names.py (no semester or slug helpers).
"CS23A0101 - Entrepreneur PAGI1 (2026 Ganjil)" becomes "Entrepreneur".
Numbers and roman numerals that belong to the name ("Algoritma 2") are kept.
"""
from __future__ import annotations

import re
import unicodedata

MAX_RAW = 300

_SHIFT = r"(?:pagi|siang|sore|malam|reguler|karyawan|eksekutif|non[ -]?reguler)"
_BRACKET_SEMESTER = re.compile(
    r"[\(\[][^\)\]]*(?:(?:19|20)\d{2}|ganjil|genap|gasal)[^\)\]]*[\)\]]", re.I
)
_YEAR_TERM = re.compile(
    r"\b(?:ta\.?\s*)?(?:19|20)\d{2}\s*[/\-]\s*(?:(?:19|20)\d{2}|\d{2})\b"
    r"|\b(?:19|20)\d{2}\s*(?:semester\s+)?(?:ganjil|genap|gasal)\b"
    r"|\b(?:ganjil|genap|gasal)\s*(?:ta\.?\s*)?(?:(?:19|20)\d{2}(?:\s*[/\-]\s*(?:19|20)?\d{2})?)?\b"
    r"|\b(?:semester|smt)\s*(?:\d+|ganjil|genap|gasal)\b"
    r"|(?<![0-9])(?:19|20)\d{2}[12](?![0-9])",
    re.I,
)
_CODE = re.compile(r"\b[a-z]{2,4}\d{2,3}[a-z]{0,2}\d{3,4}\b", re.I)
_LEADING_CODE = re.compile(r"^\s*[A-Za-z]{2,4}[ -]?\d{3,4}\s*[-:|/\u2013\u2014]\s*")
_KELAS_END = re.compile(r"\bkelas\s+\S+\s*$", re.I)
_KELAS_LABEL = re.compile(rf"\bkelas\s+(?:{_SHIFT}\s*\d*|[a-z]\d?|\d{{1,2}}|[a-z]{{2}}\d)(?![a-z0-9])", re.I)
_SHIFT_WORD = re.compile(rf"\b{_SHIFT}\s*\d*\b", re.I)
_TRAILING_CLASS = re.compile(r"(?:^|\s)(?:[A-Z]{1,2}\d)\s*$")
_TRAILING_DASH_LETTER = re.compile(r"\s[-\u2013\u2014]\s*[A-Z]\d?\s*$")
_PAREN_LETTER = re.compile(r"\(\s*[A-Za-z]\d?\s*\)\s*$")
_EMPTY_BRACKETS = re.compile(r"[\(\[]\s*[\)\]]")
_EDGE = " -\u2013\u2014:|/,.;_()[]"


def _prep(text: object) -> str:
    raw = unicodedata.normalize("NFKC", str(text or ""))[:MAX_RAW]
    raw = "".join(ch if ch.isprintable() else " " for ch in raw)
    return re.sub(r"\s+", " ", raw.replace("_", " ")).strip()


def find_code(*texts: object) -> str:
    """First course code such as CS23A0101 (lowercase), or ''."""
    for text in texts:
        m = _CODE.search(_prep(text))
        if m:
            return m.group(0).lower()
    return ""


def _tidy(text: str) -> str:
    text = _EMPTY_BRACKETS.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(_EDGE + " ")
    return re.sub(r"\s*[-\u2013\u2014]\s*[-\u2013\u2014]\s*", " - ", text).strip(_EDGE + " ")


def _retitle(name: str) -> str:
    letters = [c for c in name if c.isalpha()]
    if len(letters) > 4 and all(c.isupper() for c in letters):
        return name.title()
    return name


def clean_course_name(raw: object) -> str:
    """Display name without code, semester text or class label ('' when nothing is left)."""
    text = _prep(raw)
    if not text:
        return ""
    text = _LEADING_CODE.sub("", text)
    text = _BRACKET_SEMESTER.sub(" ", text)
    text = _YEAR_TERM.sub(" ", text)
    text = _CODE.sub(" ", text)
    text = _KELAS_LABEL.sub(" ", text)
    text = _PAREN_LETTER.sub("", text.rstrip())
    text = _tidy(text)
    text = _KELAS_END.sub("", text)
    text = _SHIFT_WORD.sub(" ", text)
    text = _tidy(text)
    text = _TRAILING_DASH_LETTER.sub("", text)
    text = _tidy(text)
    if " " in text:
        text = _TRAILING_CLASS.sub("", text)
    text = _tidy(text)
    if len(text) < 3 or not any(c.isalpha() for c in text):
        return ""
    return _retitle(text)
