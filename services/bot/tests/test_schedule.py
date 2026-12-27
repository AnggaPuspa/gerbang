"""Tests for app.routines.schedule (Requirements 12.x, 14.2, 19.x)."""
from __future__ import annotations

import os
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from hypothesis import given, settings, strategies as st

from app.routines.model import ScheduleSpec
from app.routines.schedule import next_occurrence

ZONES = (
    "Asia/Jakarta",
    "Asia/Makassar",
    "Asia/Jayapura",
    "America/New_York",
    "Europe/London",
    "Australia/Lord_Howe",
    "America/Sao_Paulo",
)
PROCESS_TZ = ("UTC", "Asia/Jakarta", "America/New_York", "Pacific/Auckland")
UTC = timezone.utc


def _ref_resolve(day: date, wall: time, tz: str) -> datetime:
    """Independent reference: scan UTC minutes for the first instant whose local
    reading is at or after the wall time on that date. In a gap this is the
    transition instant; in a fold it is the first occurrence."""
    zone = ZoneInfo(tz)
    target = datetime(day.year, day.month, day.day, wall.hour, wall.minute)
    probe = (target - timedelta(hours=27)).replace(tzinfo=UTC)
    while probe.astimezone(zone).replace(tzinfo=None) < target:
        probe += timedelta(minutes=1)
    return probe


def _ref_next(spec: ScheduleSpec, after: datetime) -> datetime | None:
    zone = ZoneInfo(spec.tz)
    if spec.kind == "once":
        cand = _ref_resolve(spec.date, spec.time, spec.tz)
        return cand if cand > after else None
    first = after.astimezone(zone).date() - timedelta(days=2)
    best = None
    for i in range(12):
        day = first + timedelta(days=i)
        if spec.kind == "weekly" and day.weekday() not in spec.weekdays:
            continue
        cand = _ref_resolve(day, spec.time, spec.tz)
        if cand > after and (best is None or cand < best):
            best = cand
    return best


@st.composite
def st_case(draw):
    tz = draw(st.sampled_from(ZONES))
    kind = draw(st.sampled_from(["once", "daily", "weekly"]))
    wall = time(draw(st.integers(0, 23)), draw(st.sampled_from([0, 15, 30, 45, 1, 59])))
    after = draw(
        st.datetimes(
            min_value=datetime(2024, 1, 1), max_value=datetime(2026, 12, 31)
        ).map(lambda d: d.replace(tzinfo=UTC))
    )
    # bias toward DST transition months
    if draw(st.booleans()):
        after = after.replace(month=draw(st.sampled_from([3, 4, 9, 10, 11])), day=draw(st.integers(1, 28)))
    day = None
    weekdays = frozenset()
    if kind == "once":
        day = after.date() + timedelta(days=draw(st.integers(-2, 20)))
    if kind == "weekly":
        weekdays = frozenset(draw(st.sets(st.integers(0, 6), min_size=1)))
    spec = ScheduleSpec(kind=kind, tz=tz, time=wall, date=day, weekdays=weekdays)
    return spec, after, draw(st.sampled_from(PROCESS_TZ))


def _set_tz(value: str) -> None:
    os.environ["TZ"] = value
    if hasattr(_time, "tzset"):
        _time.tzset()


# Feature: daily-capture-routines-natural-ask, Property 25: Next occurrence is correct, minimal and zone-based
@settings(max_examples=60, deadline=None)
@given(st_case())
def test_property_25_next_occurrence(case):
    """**Validates: Requirements 14.2, 19.6, 19.7**"""
    spec, after, process_tz = case
    old = os.environ.get("TZ")
    _set_tz(process_tz)
    try:
        result = next_occurrence(spec, after)
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        if hasattr(_time, "tzset"):
            _time.tzset()

    expected = _ref_next(spec, after)
    assert result == expected
    if result is None:
        assert spec.kind == "once"
        return
    assert result > after
    local = result.astimezone(ZoneInfo(spec.tz))
    if spec.kind == "weekly":
        assert local.weekday() in spec.weekdays or local.time() != spec.time


def test_dst_gap_resolves_to_first_instant_after_gap():
    # 2024-03-10 02:30 does not exist in New York; the gap ends at 03:00 EDT.
    spec = ScheduleSpec(kind="daily", tz="America/New_York", time=time(2, 30))
    after = datetime(2024, 3, 10, 0, 0, tzinfo=UTC)
    result = next_occurrence(spec, after)
    assert result == datetime(2024, 3, 10, 7, 0, tzinfo=UTC)  # 03:00 EDT


def test_ambiguous_time_takes_first_occurrence():
    # 2024-11-03 01:30 happens twice in New York; fold=0 is the EDT one.
    spec = ScheduleSpec(kind="daily", tz="America/New_York", time=time(1, 30))
    after = datetime(2024, 11, 3, 0, 0, tzinfo=UTC)
    assert next_occurrence(spec, after) == datetime(2024, 11, 3, 5, 30, tzinfo=UTC)


def test_elapsed_once_returns_none():
    spec = ScheduleSpec(
        kind="once", tz="Asia/Jakarta", time=time(8, 0), date=date(2024, 1, 1)
    )
    assert next_occurrence(spec, datetime(2024, 6, 1, tzinfo=UTC)) is None


# Feature: daily-capture-routines-natural-ask, Property 26: Relative day labels
# **Validates: Requirements 12.4**
@settings(max_examples=100, deadline=None)
@given(
    tz=st.sampled_from(ZONES),
    now=st.datetimes(
        min_value=datetime(2020, 1, 1), max_value=datetime(2035, 12, 31)
    ),
    offset=st.integers(min_value=-5 * 24 * 60, max_value=400 * 24 * 60),
)
def test_property_relative_day_labels(tz, now, offset):
    from app.routines.schedule import format_relative

    now = now.replace(tzinfo=UTC)
    target = now + timedelta(minutes=offset)
    zone = ZoneInfo(tz)
    t_day = target.astimezone(zone).date()
    today = now.astimezone(zone).date()
    label = format_relative(target, now, tz)
    if t_day == today:
        assert label == "Hari ini"
    elif t_day == today + timedelta(days=1):
        assert label == "Besok"
    else:
        assert label not in ("Hari ini", "Besok")
        assert f"{t_day.day} " in label
        assert (str(t_day.year) in label) == (t_day.year != today.year)


# Feature: daily-capture-routines-natural-ask, Property 27: The lateness policy
# **Validates: Requirements 19.4, 19.5**
@settings(max_examples=100, deadline=None)
@given(
    kind=st.sampled_from(["once", "daily", "weekly"]),
    late=st.one_of(
        st.integers(min_value=0, max_value=200_000).map(float),
        st.floats(min_value=0, max_value=200_000, allow_nan=False),
        st.sampled_from([0.0, 60.0, 60.5, 900.0, 900.5, 86400.0, 86400.5]),
    ),
)
def test_property_27_lateness_policy(kind, late):
    from app.routines.schedule import classify_lateness

    result = classify_lateness(kind, late)
    if late <= 60:
        assert result == "run"
    elif kind == "once":
        assert result == ("run_late" if late <= 86400 else "missed_notice")
    else:
        assert result == ("run_late" if late <= 900 else "skip")


# Feature: daily-capture-routines-natural-ask, Property 22: Schedule text round trips
# **Validates: Requirements 12.1, 12.3**
RT_ZONES = ZONES + ("Asia/Kolkata",)


@st.composite
def st_schedule_spec(draw):
    tz = draw(st.sampled_from(RT_ZONES))
    kind = draw(st.sampled_from(["once", "daily", "weekly"]))
    wall = time(draw(st.integers(0, 23)), draw(st.integers(0, 59)))
    now = draw(
        st.datetimes(min_value=datetime(2024, 1, 1), max_value=datetime(2035, 12, 31))
    ).replace(tzinfo=UTC)
    day = None
    weekdays = frozenset()
    if kind == "once":
        local_today = now.astimezone(ZoneInfo(tz)).date()
        day = local_today + timedelta(days=draw(st.integers(0, 800)))
    if kind == "weekly":
        weekdays = frozenset(draw(st.sets(st.integers(0, 6), min_size=1)))
    return ScheduleSpec(kind=kind, tz=tz, time=wall, date=day, weekdays=weekdays), now


@settings(max_examples=200, deadline=None)
@given(st_schedule_spec())
def test_property_22_schedule_text_round_trip(case):
    from app.routines.parser import parse_schedule_text
    from app.routines.schedule import format_schedule, zone_label

    spec, now = case
    text = format_schedule(spec, now)
    assert f"{spec.time.hour:02d}:{spec.time.minute:02d}" in text
    assert zone_label(spec.tz) in text
    assert text.startswith("Sekali," if spec.kind == "once" else "Tiap ")
    assert parse_schedule_text(text, now, "Asia/Makassar") == spec
