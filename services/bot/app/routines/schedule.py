"""Schedule computation and formatting for routines.

Requirements 12.1-12.4, 14.2, 19.4-19.7. Pure module: no I/O, no clock,
no Telegram. All comparisons are done in UTC; the process timezone (``TZ``)
is never consulted.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from app.routines.model import (
    ONCE_GRACE_SECONDS,
    RECURRING_GRACE_SECONDS,
    ScheduleSpec,
)

LATE_MARK_SECONDS = 60  # a delay of up to 60 s is never marked late (19.4)

WEEKDAY_FULL = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
WEEKDAY_SHORT = ("Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min")
MONTH_SHORT = (
    "Jan", "Feb", "Mar", "Apr", "Mei", "Jun",
    "Jul", "Agu", "Sep", "Okt", "Nov", "Des",
)
_SCAN_DAYS = 8


def resolve_local(day: date, wall: time, tz: str) -> datetime:
    """Resolve a local wall time to an aware UTC datetime.

    The wall time is built with ``fold=0``. An ambiguous time takes its first
    occurrence. A time inside a DST gap resolves to the first valid instant
    after the gap, which is the transition instant itself (02:30 in a gap
    from 02:00 to 03:00 resolves to 03:00 local).
    """
    naive = datetime(day.year, day.month, day.day, wall.hour, wall.minute, 0, 0)
    zone = ZoneInfo(tz)
    local = naive.replace(tzinfo=zone, fold=0)
    as_utc = local.astimezone(timezone.utc)
    if as_utc.astimezone(zone).replace(tzinfo=None) == naive:
        return as_utc
    # DST gap: fold=0 used the offset before the gap, so `as_utc` is past the
    # transition. The same wall time with the offset after the gap lies before
    # it. Bisect (whole seconds) for the first instant with the new offset.
    after_offset = naive.replace(tzinfo=zone, fold=1).utcoffset()
    low = (naive - after_offset).replace(tzinfo=timezone.utc)  # before transition
    high = as_utc  # at or after transition
    while (high - low).total_seconds() > 1:
        mid = low + (high - low) / 2
        mid = mid.replace(microsecond=0)
        if mid <= low:
            break
        if mid.astimezone(zone).utcoffset() == after_offset:
            high = mid
        else:
            low = mid
    return high


def next_occurrence(spec: ScheduleSpec, after: datetime) -> datetime | None:
    """First UTC instant strictly after ``after``; ``None`` for an elapsed once."""
    after_utc = after.astimezone(timezone.utc) if after.tzinfo else after.replace(tzinfo=timezone.utc)
    zone = ZoneInfo(spec.tz)
    start = after_utc.astimezone(zone).date()
    wall = spec.time.replace(second=0, microsecond=0, tzinfo=None)

    if spec.kind == "once":
        if spec.date is None:
            return None
        candidate = resolve_local(spec.date, wall, spec.tz)
        return candidate if candidate > after_utc else None

    # Scan one day back as well: a zone ahead of its previous offset can map the
    # previous local date onto an instant after `after`.
    for offset in range(-1, _SCAN_DAYS + 1):
        day = start + timedelta(days=offset)
        if spec.kind == "weekly" and day.weekday() not in spec.weekdays:
            continue
        candidate = resolve_local(day, wall, spec.tz)
        if candidate > after_utc:
            return candidate
    return None


def classify_lateness(
    kind: str, late_seconds: float
) -> Literal["run", "run_late", "skip", "missed_notice"]:
    """Grace policy for an occurrence that is ``late_seconds`` overdue.

    ``kind`` is the schedule kind (``once``, ``daily``, ``weekly``).
    A delay of 60 s or less is never marked late.
    """
    if kind == "once":
        if late_seconds <= LATE_MARK_SECONDS:
            return "run"
        if late_seconds <= ONCE_GRACE_SECONDS:
            return "run_late"
        return "missed_notice"
    if late_seconds <= LATE_MARK_SECONDS:
        return "run"
    if late_seconds <= RECURRING_GRACE_SECONDS:
        return "run_late"
    return "skip"


# Abbreviations a user may type after a time ("jam 8 WITA"), accepted by the routine parser
# and shown back for the same zones. Any other zone is shown by its IANA name.
ZONE_ALIASES = {"WIB": "Asia/Jakarta", "WITA": "Asia/Makassar", "WIT": "Asia/Jayapura"}
_ALIAS_OF = {tz: abbr for abbr, tz in ZONE_ALIASES.items()}


def zone_label(tz: str) -> str:
    return _ALIAS_OF.get(tz, tz)


def _format_weekdays(weekdays: frozenset[int]) -> str:
    days = sorted(weekdays)
    if len(days) >= 3 and days[-1] - days[0] == len(days) - 1:
        return f"{WEEKDAY_FULL[days[0]]}–{WEEKDAY_FULL[days[-1]]}"
    names = [WEEKDAY_FULL[d] for d in days]
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " dan " + names[-1]


def _format_date(day: date, with_year: bool) -> str:
    text = f"{WEEKDAY_SHORT[day.weekday()]} {day.day} {MONTH_SHORT[day.month - 1]}"
    return f"{text} {day.year}" if with_year else text


def format_schedule(spec: ScheduleSpec, now: datetime) -> str:
    """Indonesian text for a schedule, e.g. ``Tiap hari jam 08:00 UTC``."""
    clock = f"{spec.time.hour:02d}:{spec.time.minute:02d}"
    zone = zone_label(spec.tz)
    if spec.kind == "daily":
        return f"Tiap hari jam {clock} {zone}"
    if spec.kind == "weekly":
        return f"Tiap {_format_weekdays(spec.weekdays)} jam {clock} {zone}"
    assert spec.date is not None
    local_today = _to_utc(now).astimezone(ZoneInfo(spec.tz)).date()
    with_year = spec.date.year != local_today.year or spec.date < local_today
    return f"Sekali, {_format_date(spec.date, with_year)} {clock} {zone}"


def format_relative(target: datetime, now: datetime, tz: str) -> str:
    """``Hari ini``, ``Besok`` or weekday and date, in the zone ``tz``."""
    zone = ZoneInfo(tz)
    target_day = _to_utc(target).astimezone(zone).date()
    today = _to_utc(now).astimezone(zone).date()
    if target_day == today:
        return "Hari ini"
    if target_day == today + timedelta(days=1):
        return "Besok"
    return _format_date(target_day, target_day.year != today.year)


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
