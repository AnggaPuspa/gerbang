"""Academic semester identity: ``<year>-<ganjil|genap>``. Pure, no I/O, never raises.

Terms: ganjil/gasal/fall/autumn/odd are the odd (first) term, genap/spring/even the even term.
Sources, strongest first: a text label (``(2026 Ganjil)``, ``Fall 2026``, ``Ganjil 2026/2027``,
``2026/2027 Genap``, ``Gasal``), a period code (``20261`` = 2026 ganjil, ``20262`` = 2026
genap), the course start date, and finally the majority of the other active courses.

The year is always the first year written in the label or code ("2026/2027 Genap" is
``2026-genap``), so one academic year keeps one year number. Start-date rule, in the same
academic-year numbering: Aug to Dec is ganjil of that year, Jan is ganjil of the previous
year, Feb to Jul is genap of the previous year.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

GANJIL = "ganjil"
GENAP = "genap"
_ODD = frozenset({GANJIL, "gasal", "fall", "autumn", "odd", "1"})
_EVEN = frozenset({GENAP, "spring", "even", "2"})
MIN_YEAR = 2000
MAX_YEAR = 2100
FALLBACK_SLUG = "tanpa-semester"

_TERM = r"(ganjil|genap|gasal|fall|autumn|odd|spring|even)"
_YEARS = r"((?:19|20)\d{2})(?:\s*[/\-]\s*(?:(?:19|20)\d{2}|\d{2}))?"
_LABEL_YEAR_FIRST = re.compile(rf"\b{_YEARS}\s*[ ,:\-]?\s*(?:semester\s+)?{_TERM}\b", re.I)
_LABEL_TERM_FIRST = re.compile(rf"\b{_TERM}\s*[ ,:\-]?\s*(?:ta\.?\s*|tahun\s+)?{_YEARS}", re.I)
_CODE = re.compile(r"(?<![0-9])((?:19|20)\d{2})([12])(?![0-9])")


@dataclass(frozen=True)
class Semester:
    year: int
    term: str  # "ganjil" | "genap"

    @property
    def slug(self) -> str:
        return f"{self.year}-{self.term}"

    @property
    def order(self) -> tuple[int, int]:
        return (self.year, 0 if self.term == GANJIL else 1)


def _make(year: str | int, term: str) -> Semester | None:
    try:
        y = int(year)
    except (TypeError, ValueError):
        return None
    if not MIN_YEAR <= y <= MAX_YEAR:
        return None
    t = term.lower()
    t = GANJIL if t in _ODD else GENAP if t in _EVEN else ""
    return Semester(y, t) if t else None


def semester_from_label(text: str) -> Semester | None:
    """Semester written as words next to a year, or None."""
    sample = (text or "")[:300]
    m = _LABEL_YEAR_FIRST.search(sample)
    if m:
        return _make(m.group(1), m.group(2))
    m = _LABEL_TERM_FIRST.search(sample)
    return _make(m.group(2), m.group(1)) if m else None


def semester_from_code(text: str) -> Semester | None:
    """Period code ``<year><1|2>`` such as 20261, as a standalone number."""
    for m in _CODE.finditer((text or "")[:300]):
        found = _make(m.group(1), m.group(2))
        if found:
            return found
    return None


def semester_from_date(ts: int | float | datetime | None) -> Semester | None:
    """Semester a start timestamp (or date) falls in, by the academic-year rule above."""
    try:
        if isinstance(ts, datetime):
            when = ts
        elif ts and int(ts) > 0:
            when = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        else:
            return None
    except (OverflowError, OSError, ValueError, TypeError):
        return None
    if when.month >= 8:
        return _make(when.year, GANJIL)
    if when.month == 1:
        return _make(when.year - 1, GANJIL)
    return _make(when.year - 1, GENAP)


def detect_semester(texts: Iterable[str], startdate: int | float | None = 0) -> Semester | None:
    """First usable semester from labels, then codes, then the start date."""
    items = [t for t in texts if isinstance(t, str) and t]
    for finder in (semester_from_label, semester_from_code):
        for text in items:
            found = finder(text)
            if found:
                return found
    return semester_from_date(startdate)


def current_semester(found: Iterable[Semester | None], now: datetime | None = None) -> Semester | None:
    """Majority semester among courses; ties go to the latest. Clock date when none is known."""
    counts = Counter(s for s in found if s is not None)
    if counts:
        return max(counts, key=lambda s: (counts[s], s.order))
    return semester_from_date(now)
