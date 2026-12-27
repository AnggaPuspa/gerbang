"""Property test for routine tool validation (task 7.4).

Property 16 of the personal-agent design. The oracle below is written from
Requirement 8.2 and 8.6 and does not call validate_routine.
"""
from __future__ import annotations

import asyncio
import json
import re
import tempfile
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from hypothesis import HealthCheck, given, settings, strategies as st

from app.agent.tools import ToolContext, ToolRegistry
from app.agent.tools_routines import build_routine_tools
from app.routines.engine import RoutineEngine
from app.routines.repo import RoutineRepo
from app.store import Store
from tests.conftest import FakeBot, FakeClock

PROP = settings(max_examples=200, deadline=None, suppress_health_check=list(HealthCheck))

# 2030-01-01 00:00 UTC = 08:00 WITA.
START = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)
MAX_ROUTINES = 20  # Requirement 8.6

VALID_TZ = ["Asia/Makassar", "UTC", "Asia/Jakarta", "America/New_York", "Europe/London"]
BAD_TZ = ["Mars/Base", "Not/AZone", "WITA", "Asia/Nowhere"]


class _Runner:
    def enqueue(self, *a, **kw):
        pass

    def enqueue_missed_notice(self, *a, **kw):
        pass

    def request_manual(self, routine):
        return True


class Env:
    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.store = Store(str(Path(self._tmp.name) / "bot.db"))
        self.clock = FakeClock(START)
        self.repo = RoutineRepo(self.store)
        runner = _Runner()
        engine = RoutineEngine(self.repo, self.store, runner, FakeBot(), 42, self.clock, 15)
        self.registry = ToolRegistry()
        for tool in build_routine_tools():
            self.registry.register(tool)
        self.ctx = ToolContext(
            {
                "routine_repo": self.repo,
                "routine_engine": engine,
                "routine_runner": runner,
                "clock": self.clock,
            },
            None,
            42,
            START,
        )

    async def create(self, args: dict):
        return await self.registry.execute(
            self.ctx,
            "routine_create",
            json.dumps(args),
            deadline=_time.monotonic() + 30,
            tool_timeout=10,
            output_chars=4000,
        )

    def close(self) -> None:
        try:
            self.store.close()
        finally:
            self._tmp.cleanup()


# ------------------------------------------------------------------ strategies
names_st = st.one_of(
    st.just(""),
    st.just("   "),
    st.text(alphabet="abcXYZ 019-", max_size=12),
    st.text(alphabet="Rutinitas \u2615\u65e5\u672c\u00e9\u00fc", min_size=1, max_size=30),
    st.integers(58, 64).map(lambda n: "n" * n),
    st.integers(58, 64).map(lambda n: "\u65e5" * n),
    st.just("  dua   spasi  "),
)
prompts_st = st.one_of(
    st.just(""),
    st.just("  \n "),
    st.text(alphabet="abc XYZ.\u00e9\u2615", max_size=40),
    st.integers(998, 1003).map(lambda n: "p" * n),
    st.integers(1, 3).map(lambda n: " " * n + "p" * 1000 + " " * n),
)
kinds_st = st.sampled_from(["agent", "reminder", "agent", "reminder", "memory", "", "AGENT"])
types_st = st.sampled_from(["once", "daily", "weekly", "monthly"])
times_st = st.one_of(
    st.tuples(st.integers(0, 23), st.integers(0, 59)).map(lambda t: f"{t[0]:02d}:{t[1]:02d}"),
    st.tuples(st.integers(0, 23), st.integers(0, 59)).map(lambda t: f"{t[0]}:{t[1]:02d}"),
    st.tuples(st.integers(0, 23), st.integers(0, 59)).map(lambda t: f"{t[0]:02d}.{t[1]:02d}"),
    st.tuples(st.integers(0, 23), st.integers(0, 59)).map(lambda t: f"{t[0]}.{t[1]:02d}"),
    st.sampled_from(["08:00", "07:59", "08:01", "00:00", "23:59"]),
    st.sampled_from(["24:00", "25:61", "9:60", "abc", "", "0900", "9", "12:5", "1:2:3", "12-30"]),
)
dates_st = st.one_of(
    st.none(),
    st.sampled_from(
        ["2029-12-30", "2029-12-31", "2030-01-01", "2030-01-02", "2030-02-10", "2030-06-15", "2031-01-01"]
    ),
    st.sampled_from(["2030-13-01", "2030-02-30", "01-02-2030", "kemarin", "", "2030/01/02"]),
)
weekdays_st = st.one_of(
    st.none(),
    st.lists(st.integers(1, 7), max_size=4),
    st.lists(st.integers(0, 9), min_size=1, max_size=3),
    st.just([]),
)
tz_st = st.one_of(st.none(), st.sampled_from(VALID_TZ), st.sampled_from(BAD_TZ))


@st.composite
def schedules(draw):
    sched: dict = {"type": draw(types_st), "time": draw(times_st)}
    d = draw(dates_st)
    if d is not None:
        sched["date"] = d
    w = draw(weekdays_st)
    if w is not None:
        sched["weekdays"] = w
    tz = draw(tz_st)
    if tz is not None:
        sched["timezone"] = tz
    return sched


@st.composite
def create_args(draw):
    return {
        "name": draw(names_st),
        "kind": draw(kinds_st),
        "schedule": draw(schedules()),
        "prompt": draw(prompts_st),
    }


@st.composite
def mostly_valid_args(draw):
    """Valid-leaning arguments, so a list of them reaches the 20 routine limit."""
    typ = draw(st.sampled_from(["daily", "weekly", "once"]))
    sched: dict = {
        "type": typ,
        "time": draw(st.sampled_from(["09:00", "7.30", "21:45", "08:30"])),
    }
    if typ == "weekly":
        sched["weekdays"] = draw(st.lists(st.integers(1, 7), min_size=1, max_size=7))
    if typ == "once":
        sched["date"] = draw(st.sampled_from(["2030-03-01", "2031-01-01", "2030-01-02"]))
    if draw(st.booleans()):
        sched["timezone"] = draw(st.sampled_from(VALID_TZ))
    args = {
        "name": draw(st.text(alphabet="abc XYZ", min_size=1, max_size=20)) + "!",
        "kind": draw(st.sampled_from(["agent", "reminder"])),
        "schedule": sched,
        "prompt": draw(st.text(alphabet="abc XYZ", min_size=1, max_size=30)) + "!",
    }
    if draw(st.integers(0, 9)) == 0:  # occasionally break one rule
        args["name"] = ""
    return args


# ---------------------------------------------------------------------- oracle
_TIME_RE = re.compile(r"^([0-9]{1,2})[:.]([0-9]{2})$")


def oracle(args: dict, *, existing: int) -> dict | None:
    """Return the expected stored routine, or None when it must be rejected.

    Rules (Requirement 8.2 and 8.6): name 1..60 characters after whitespace is
    collapsed, prompt 1..1000 characters after trimming, kind agent or
    reminder, schedule type once/daily/weekly with HH:MM or HH.MM time, once
    needs a date that is not in the past and no weekdays, weekly needs
    weekdays in 1..7 and no date, daily needs neither, a valid timezone
    (default Asia/Makassar), and at most 20 routines.
    """
    if existing >= MAX_ROUTINES:
        return None
    name = " ".join(args["name"].split())
    if not 1 <= len(name) <= 60:
        return None
    prompt = args["prompt"].strip()
    if not 1 <= len(prompt) <= 1000:
        return None
    if args["kind"] not in ("agent", "reminder"):
        return None
    s = args["schedule"]
    if s["type"] not in ("once", "daily", "weekly"):
        return None
    m = _TIME_RE.match(s["time"])
    if m is None or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    wall = time(int(m.group(1)), int(m.group(2)))
    tz = s.get("timezone", "Asia/Makassar")
    if tz not in VALID_TZ:
        return None
    weekdays = s.get("weekdays")
    if weekdays is not None and any(d < 1 or d > 7 for d in weekdays):
        return None
    day = None
    if "date" in s:
        try:
            day = date.fromisoformat(s["date"])
        except ValueError:
            return None
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", s["date"]):
            return None
    if s["type"] == "once":
        if day is None or weekdays:
            return None
        local = datetime(day.year, day.month, day.day, wall.hour, wall.minute, tzinfo=ZoneInfo(tz))
        if local <= START:  # a time that is already past (or now) is rejected
            return None
    elif s["type"] == "daily":
        if day is not None or weekdays:
            return None
    else:
        if day is not None or not weekdays:
            return None
    return {
        "name": name,
        "kind": args["kind"],
        "purpose": prompt,
        "type": s["type"],
        "time": wall,
        "tz": tz,
        "date": day if s["type"] == "once" else None,
        "weekdays": frozenset(d - 1 for d in (weekdays or [])) if s["type"] == "weekly" else frozenset(),
    }


def _stored(routine) -> dict:
    return {
        "name": routine.name,
        "kind": routine.kind,
        "purpose": routine.purpose,
        "type": routine.schedule.kind,
        "time": routine.schedule.time,
        "tz": routine.schedule.tz,
        "date": routine.schedule.date,
        "weekdays": routine.schedule.weekdays,
    }


def _is_error_text(out) -> bool:
    # Registry-level rejections (enum, range) start with "Argumen tidak valid",
    # handler-level rejections start with "Error".
    if out.kind == "error":
        return out.text.startswith(("Error", "Argumen tidak valid"))
    return out.kind == "result" and out.text.startswith("Error")


async def _create_and_check(env: Env, args: dict) -> bool:
    before = env.repo.list_routines()
    expected = oracle(args, existing=len(before))
    out = await env.create(args)
    after = env.repo.list_routines()
    if expected is None:
        assert len(after) == len(before), (args, out)
        assert _is_error_text(out), (args, out)
        return False
    assert out.kind == "result" and not out.text.startswith("Error"), (args, out)
    assert len(after) == len(before) + 1, (args, out)
    saved = env.repo.get_routine(max(r.id for r in after))  # reload from the store
    assert _stored(saved) == expected, args
    assert saved.status == "active" and saved.next_run_at is not None
    assert saved.next_run_at > START
    assert saved.scope.kind == "none"
    return True


# ------------------------------------------------------------------ Property 16
# Feature: personal-agent, Property 16: Routine tool validation
# **Validates: Requirements 8.2, 8.6**
@PROP
@given(args=create_args())
def test_property_16_create_saves_exactly_when_valid(args):
    env = Env()
    try:
        asyncio.run(_create_and_check(env, args))
    finally:
        env.close()


# Feature: personal-agent, Property 16: Routine tool validation
# **Validates: Requirements 8.2, 8.6**
@PROP
@given(batch=st.lists(st.one_of(mostly_valid_args(), create_args()), min_size=1, max_size=26))
def test_property_16_limit_of_20_holds_across_creates(batch):
    env = Env()
    try:
        async def go():
            for args in batch:
                await _create_and_check(env, args)
                assert len(env.repo.list_routines()) <= MAX_ROUTINES

        asyncio.run(go())
    finally:
        env.close()


# Feature: personal-agent, Property 16: Routine tool validation
# **Validates: Requirements 8.6**
@settings(max_examples=100, deadline=None, suppress_health_check=list(HealthCheck))
@given(extra=st.integers(1, 4), seed=mostly_valid_args().filter(lambda a: a["name"] != "" and a["schedule"]["type"] != "once"))
def test_property_16_twenty_one_st_is_rejected(extra, seed):
    env = Env()
    try:
        async def go():
            for i in range(MAX_ROUTINES):
                assert await _create_and_check(env, {**seed, "name": f"r{i}"})
            for j in range(extra):
                out = await env.create({**seed, "name": f"extra{j}"})
                assert _is_error_text(out)
                assert len(env.repo.list_routines()) == MAX_ROUTINES

        asyncio.run(go())
    finally:
        env.close()
