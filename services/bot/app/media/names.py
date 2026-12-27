"""Worker-proposed file names. Never contain dates, times or long digit runs."""
from __future__ import annotations

import re

from app.naming import slugify

_MONTHS = (
    "jan|januari|feb|februari|mar|maret|march|apr|april|mei|may|jun|juni|june|jul|juli|july|"
    "agu|agt|agustus|aug|august|sep|sept|september|okt|oktober|oct|october|nov|november|"
    "des|desember|dec|december"
)
_DATE_WORDS_RE = re.compile(rf"\b\d{{1,2}}\s+(?:{_MONTHS})\b|\b(?:{_MONTHS})\s+\d{{4}}\b", re.I)
_TIME_RE = re.compile(r"(?<!\d)\d{1,2}[.:]\d{2}(?:[.:]\d{2})?(?!\d)")
_JUNK_WORDS = frozenset({"pukul", "jam", "wib", "wita", "wit"})


def safe_name(raw: str) -> str:
    """Slug without timestamps: underscores split tokens, digit runs of 3+ are dropped."""
    text = (raw or "").replace("_", " ")
    text = _TIME_RE.sub(" ", _DATE_WORDS_RE.sub(" ", text))
    words = [
        w for w in slugify(text, max_words=12).split("-")
        if w and not (w.isdigit() and len(w) >= 3) and w not in _JUNK_WORDS
    ]
    return "-".join(words[:6])
