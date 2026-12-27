"""Example tests for RoutineEngine (task 13.4). Properties 28-30, 40 come later."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

import asyncio
import functools

import pytest

from app.routines.engine import RoutineEngine
from app.routines.model import BankScope, ScheduleSpec
from app.routines.repo import RoutineRepo
from app.memory.history import AnswerState
from app.store import Store, to_local_iso
from tests.conftest import FakeBot, FakeClock

START = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)


def sync(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        return asyncio.run(fn(*a, **kw))

    wrapper.__signature__ = __import__('inspect').signature(fn)
    return wrapper


class RecordingRunner:
    def __init__(self) -> None:
        self.runs: list[tuple] = []
        self.notices: list[tuple] = []

    def enqueue(self, routine, scheduled_at, late_seconds, late_marked):
        self.runs.append((routine.id, scheduled_at, late_seconds, late_marked))

    def enqueue_missed_notice(self, routine, scheduled_at):
        self.notices.append((routine.id, scheduled_at))


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "state" / "bot.db"))
    clock = FakeClock(START)
    repo = RoutineRepo(store)
    runner = RecordingRunner()
    bot = FakeBot()
    engine = RoutineEngine(repo, store, runner, bot, 42, clock, 15)
    return store, clock, repo, runner, bot, engine


def _daily(hour: int) -> ScheduleSpec:
    return ScheduleSpec(kind="daily", tz="UTC", time=time(hour, 0))


def _once(day: date, hour: int) -> ScheduleSpec:
    return ScheduleSpec(kind="once", tz="UTC", time=time(hour, 0), date=day)


@sync
async def test_due_routine_runs_once_and_advances(env):
    _, clock, repo, runner, _, engine = env
    r = repo.create_routine("a", "reminder", _daily(1), "x", BankScope("none"), clock.now())
    clock.advance(hours=1, seconds=10)
    await engine.tick()
    await engine.tick()
    assert len(runner.runs) == 1
    assert runner.runs[0][3] is False
    after = repo.get_routine(r.id)
    assert after.next_run_at == START + timedelta(days=1, hours=1)


@sync
async def test_late_recurring_is_marked_and_very_late_is_skipped(env):
    _, clock, repo, runner, _, engine = env
    a = repo.create_routine("a", "reminder", _daily(1), "x", BankScope("none"), clock.now())
    clock.advance(hours=1, minutes=10)
    await engine.tick()
    assert runner.runs[0][3] is True
    clock.advance(days=1, hours=2)  # next occurrence now 3 h late
    await engine.tick()
    assert len(runner.runs) == 1
    assert repo.get_run_state(a.id, START + timedelta(days=1, hours=1)) == "skipped"


@sync
async def test_once_later_than_24h_sends_one_notice(env):
    _, clock, repo, runner, _, engine = env
    r = repo.create_routine(
        "o", "reminder", _once(date(2030, 1, 1), 1), "x", BankScope("none"), clock.now()
    )
    clock.advance(days=2)
    await engine.tick()
    await engine.tick()
    assert runner.runs == []
    assert len(runner.notices) == 1
    assert repo.get_routine(r.id).status == "done"


@sync
async def test_start_marks_claimed_interrupted_without_resend(env):
    _, clock, repo, runner, _, engine = env
    r = repo.create_routine("a", "reminder", _daily(1), "x", BankScope("none"), clock.now())
    clock.advance(hours=1)
    await engine.tick()
    assert repo.get_run_state(r.id, START + timedelta(hours=1)) == "claimed"
    await engine.start()
    assert repo.get_run_state(r.id, START + timedelta(hours=1)) == "failed"
    assert len(runner.runs) == 1


@sync
async def test_pause_blocks_and_resume_schedules_next(env):
    _, clock, repo, runner, _, engine = env
    r = repo.create_routine("a", "reminder", _daily(1), "x", BankScope("none"), clock.now())
    assert engine.pause(r.id).next_run_at is None
    clock.advance(hours=3)
    await engine.tick()
    assert runner.runs == []
    resumed = engine.resume(r.id)
    assert resumed.status == "active"
    assert resumed.next_run_at == START + timedelta(days=1, hours=1)


@sync
async def test_sweep_sessions_sends_one_silent_line(env):
    store, clock, _, _, bot, engine = env
    store.open_ask_session(None, "q", "a", [77], clock.now().isoformat(), 10)
    clock.advance(minutes=16)
    await engine.tick()
    await engine.tick()
    names = bot.names()
    assert names.count("send_message") == 1
    assert names.count("edit_message_reply_markup") == 1
    send = [kw for n, kw in bot.calls if n == "send_message"][0]
    assert send["disable_notification"] is True


# ---------------------------------------------------------------------------
# Property 28: occurrences are sent exactly once across ticks and restarts
# ---------------------------------------------------------------------------
import tempfile
from pathlib import Path

from hypothesis import given, settings as hsettings, strategies as st

from app.routines.model import ONCE_GRACE_SECONDS, RECURRING_GRACE_SECONDS

_BASE_DAY = datetime(2030, 1, 1, tzinfo=timezone.utc)


def _first_daily_after(hour: int, t: datetime) -> datetime:
    """Independent oracle: first daily occurrence at ``hour`` UTC strictly after t."""
    cand = t.replace(hour=hour, minute=0, second=0, microsecond=0)
    while cand <= t:
        cand += timedelta(days=1)
    return cand


@st.composite
def _scenarios(draw):
    h0 = draw(st.integers(0, 20))
    base = h0 * 3600 + draw(st.integers(3000, 3599))  # never exactly on an hour
    daily_hours = draw(st.lists(st.integers(h0 + 1, h0 + 2), min_size=1, max_size=3))
    once_hours = draw(st.lists(st.integers(h0 + 1, h0 + 2), max_size=2))
    once_days = draw(st.lists(st.integers(0, 2), min_size=len(once_hours), max_size=len(once_hours)))
    paused_hour = draw(st.one_of(st.none(), st.integers(h0 + 1, h0 + 2)))
    steady = draw(st.booleans())
    gap = st.integers(1, 30) if steady else st.one_of(
        st.integers(1, 40), st.integers(60, 200_000)
    )
    steps = draw(
        st.lists(st.tuples(st.sampled_from(["tick", "tick", "tick", "restart"]), gap),
                 min_size=1, max_size=60)
    )
    return base, daily_hours, list(zip(once_days, once_hours)), paused_hour, steady, steps


@hsettings(max_examples=60, deadline=None)
@given(_scenarios())
def test_property_28_exactly_once_across_ticks_and_restarts(scenario):
    """**Validates: Requirements 14.1, 19.1, 19.2, 19.3, 19.4, 19.5, 19.6**"""
    base, daily_hours, onces, paused_hour, steady, steps = scenario
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        path = str(Path(tmp) / "bot.db")
        clock = FakeClock(_BASE_DAY + timedelta(seconds=base))
        runner = RecordingRunner()

        def build():
            store = Store(path)
            return store, RoutineRepo(store), RoutineEngine(
                RoutineRepo(store), store, runner, FakeBot(), 42, clock, 15
            )

        store, repo, engine = build()
        now = clock.now()
        daily = {}  # id -> hour
        once = {}  # id -> scheduled datetime
        for i, h in enumerate(daily_hours):
            daily[repo.create_routine(f"d{i}", "reminder", _daily(h), "x",
                                      BankScope("none"), now).id] = h
        for i, (day, h) in enumerate(onces):
            when = _BASE_DAY + timedelta(days=day, hours=h)
            if when <= now:
                continue
            once[repo.create_routine(f"o{i}", "reminder", _once(when.date(), h), "x",
                                     BankScope("none"), now).id] = when
        paused_id = None
        if paused_hour is not None:
            paused_id = repo.create_routine("p", "reminder", _daily(paused_hour), "x",
                                            BankScope("none"), now).id
            engine.pause(paused_id)

        prev = now  # time of the previous completed tick (or creation)
        for op, gap in steps:
            clock.advance(gap)
            t = clock.now()
            seen_runs, seen_notices = len(runner.runs), len(runner.notices)
            if op == "restart":
                store.close()
                store, repo, engine = build()
                await_start = engine.start()
            else:
                await_start = engine.tick()
            asyncio.run(await_start)

            new_runs = {(r[0], r[1]) for r in runner.runs[seen_runs:]}
            new_notices = {(n[0], n[1]) for n in runner.notices[seen_notices:]}

            # at most once, never for a paused routine
            all_keys = [(r[0], r[1]) for r in runner.runs] + list(runner.notices)
            assert len(all_keys) == len(set(all_keys))
            assert all(k[0] != paused_id for k in all_keys)

            for rid, h in daily.items():
                s = _first_daily_after(h, prev)
                if s <= t and (t - s).total_seconds() <= RECURRING_GRACE_SECONDS:
                    assert (rid, s) in new_runs  # exactly once, in grace
                else:
                    assert not any(k[0] == rid and k[1] == s for k in new_runs)
                # stored next occurrence is the first after the current time
                assert repo.get_routine(rid).next_run_at == _first_daily_after(h, t)

            for rid, s in once.items():
                due = s > prev and s <= t
                late = (t - s).total_seconds()
                if due and late <= ONCE_GRACE_SECONDS:
                    assert (rid, s) in new_runs
                elif due:
                    assert (rid, s) in new_notices and (rid, s) not in new_runs
                if s <= t and (s > prev or repo.get_routine(rid).status == "done"):
                    assert repo.get_routine(rid).status == "done"

            if steady:  # 19.4: started within 60 s when gaps are at most 30 s
                for r in runner.runs[seen_runs:]:
                    assert r[2] <= 60 and r[3] is False
            prev = t
        store.close()


# ---------------------------------------------------------------------------
# Property 29: pause, resume and manual runs
# Manual-run invariants (row, next occurrence, status and run log untouched)
# belong to the runner (task 13.7) and are tested there; only the engine-side
# invariants are covered here.
# ---------------------------------------------------------------------------
@st.composite
def _pause_scenarios(draw):
    hour = draw(st.integers(1, 22))
    base = draw(st.integers(0, 3 * 86400))  # offset from _BASE_DAY
    kind = draw(st.sampled_from(["daily", "once"]))
    once_offset = draw(st.integers(120, 3 * 86400))
    pause_gap = draw(st.integers(0, 4 * 86400))
    gap2 = draw(st.integers(0, 3 * 86400))
    return hour, base * 1 + 17, kind, once_offset, pause_gap, gap2


@hsettings(max_examples=100, deadline=None)
@given(_pause_scenarios())
def test_property_29_pause_resume_idempotent_and_skips_missed(scenario):
    """**Validates: Requirements 14.2, 14.4, 15.2**"""
    hour, base, kind, once_offset, pause_gap, gap2 = scenario
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = Store(str(Path(tmp) / "bot.db"))
        clock = FakeClock(_BASE_DAY + timedelta(seconds=base))
        repo = RoutineRepo(store)
        runner = RecordingRunner()
        engine = RoutineEngine(repo, store, runner, FakeBot(), 42, clock, 15)
        now = clock.now()
        if kind == "daily":
            spec = _daily(hour)
        else:
            when = (now + timedelta(seconds=once_offset)).replace(second=0, microsecond=0)
            spec = ScheduleSpec(kind="once", tz="UTC", time=when.time(), date=when.date())
        r = repo.create_routine("r", "reminder", spec, "x", BankScope("none"), now)

        # pausing twice equals pausing once
        once_paused = engine.pause(r.id)
        assert once_paused.status == "paused" and once_paused.next_run_at is None
        clock.advance(pause_gap)
        assert engine.pause(r.id) == once_paused

        # a paused routine is never claimed, however much time passes
        asyncio.run(engine.tick())
        assert runner.runs == [] and runner.notices == []
        assert repo.due_routines(clock.now()) == []

        # resume: strictly after now, nothing missed during the pause runs
        t1 = clock.now()
        resumed = engine.resume(r.id)
        if kind == "once" and spec_instant(spec) <= t1:
            assert resumed.status == "paused" and resumed.next_run_at is None
            assert engine.resume(r.id) == resumed
            asyncio.run(engine.tick())
            assert runner.runs == [] and runner.notices == []
        else:
            expected = (
                _first_daily_after(hour, t1) if kind == "daily" else spec_instant(spec)
            )
            assert resumed.status == "active"
            assert resumed.next_run_at == expected and expected > t1
            # activating twice equals once
            assert engine.resume(r.id) == resumed
            asyncio.run(engine.tick())
            assert runner.runs == [] and runner.notices == []
            # the only run is the one at the new next occurrence
            clock.advance(gap2)
            asyncio.run(engine.tick())
            t2 = clock.now()
            assert all(run[1] == expected for run in runner.runs)
            assert len(runner.runs) <= 1
            if expected <= t2 and (t2 - expected).total_seconds() <= RECURRING_GRACE_SECONDS:
                assert len(runner.runs) == 1
            # nothing from the paused window was recorded in the run log
            if kind == "daily":
                missed = _first_daily_after(hour, now)
                if missed < expected:
                    assert repo.get_run_state(r.id, missed) is None
        store.close()


def spec_instant(spec: ScheduleSpec) -> datetime:
    return datetime.combine(spec.date, spec.time, tzinfo=timezone.utc)



# --------------------------------------------------------------------------
# Property 40: Retention windows
# Feature: daily-capture-routines-natural-ask, Property 40: Retention windows
# **Validates: Requirements 7.2, 13.7, 25.7**
# --------------------------------------------------------------------------
_HOUR = 3600
_DAY = 24 * _HOUR
_PURGE_NOW = datetime(2030, 6, 1, 12, 0, tzinfo=timezone.utc)


def _age_strategy(limit: int):
    """Ages straddling ``limit`` (seconds), including the exact boundary."""
    return st.one_of(
        st.integers(0, 2 * limit),
        st.sampled_from([limit - 1, limit, limit + 1]),
    )


@hsettings(max_examples=60, deadline=None)
@given(
    draft_ages=st.lists(_age_strategy(_DAY), max_size=4),
    prompt_ages=st.lists(_age_strategy(_DAY), max_size=4),
    retry_ages=st.lists(_age_strategy(_DAY), max_size=4),
    run_ages=st.lists(_age_strategy(30 * _DAY), max_size=4),
    done_ages=st.lists(_age_strategy(7 * _DAY), max_size=3),
    answer_ages=st.lists(_age_strategy(30 * _DAY), max_size=4),
)
def test_property_retention_windows(
    draft_ages, prompt_ages, retry_ages, run_ages, done_ages, answer_ages
):
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(str(Path(tmp) / "bot.db"))
        repo = RoutineRepo(store)
        now = _PURGE_NOW

        def ago(seconds: int) -> datetime:
            return now - timedelta(seconds=seconds)

        drafts = [
            (repo.create_draft(f"d{i}", "reminder", _daily(1), "x", BankScope("none"), ago(a)).id, a)
            for i, a in enumerate(draft_ages)
        ]
        prompts = []
        for i, a in enumerate(prompt_ages):
            repo.put_prompt(1000 + i, "draft", "x", "name", ago(a))
            prompts.append((1000 + i, a))
        retries = []
        for i, a in enumerate(retry_ages):
            repo.put_capture_retry(2000 + i, "photo", f"f{i}", None, None, ago(a))
            retries.append((2000 + i, a))

        # run-log rows hang off one active daily routine (never purged)
        host = repo.create_routine("host", "reminder", _daily(1), "x", BankScope("none"), ago(0))
        for i, a in enumerate(run_ages):
            with store.transaction() as c:
                c.execute(
                    "INSERT INTO routine_run (routine_id, scheduled_at, state, late_seconds,"
                    " claimed_at, finished_at) VALUES (?,?,?,?,?,?)",
                    (host.id, 10_000 + i, "sent", 0, int(ago(a).timestamp()),
                     int(ago(a).timestamp())),
                )
        # done once-routines, last run `a` seconds ago
        done = []
        for i, a in enumerate(done_ages):
            r = repo.create_routine(
                f"o{i}", "reminder", _once(date(2031, 1, 1), 1), "x", BankScope("none"), ago(a)
            )
            with store.transaction() as c:
                c.execute(
                    "UPDATE routine SET status='done', next_run_at=NULL, last_run_at=?,"
                    " updated_at=? WHERE id=?",
                    (int(ago(a).timestamp()), int(ago(a).timestamp()), r.id),
                )
            done.append((r.id, a))
        # answer message ids
        with store._lock:
            for i, a in enumerate(answer_ages):
                store._record_message_ids("s-old", [3000 + i], to_local_iso(ago(a)))
            store._conn.commit()

        repo.purge_housekeeping(now)
        store.purge_ask_data(now, 30)

        for did, a in drafts:
            assert (repo.get_draft(did) is not None) == (a <= _DAY)
        for mid, a in prompts:
            assert (repo.get_prompt(mid) is not None) == (a <= _DAY)
        for mid, a in retries:
            assert (repo.get_capture_retry(mid) is not None) == (a <= _DAY)
        for rid, a in done:
            assert (repo.get_routine(rid) is not None) == (a <= 7 * _DAY)
        with store.transaction() as c:
            kept_runs = sorted(
                now.timestamp() - row["claimed_at"]
                for row in c.execute("SELECT claimed_at FROM routine_run")
            )
        assert kept_runs == sorted(float(a) for a in run_ages if a <= 30 * _DAY)
        for i, a in enumerate(answer_ages):
            state = store.answer_message_state(3000 + i, now, 30)
            assert (state != AnswerState.UNKNOWN) == (a <= 30 * _DAY)
        store.close()


# ------------------------------------------------------- Property 32: drafts


@hsettings(max_examples=60, deadline=None)
@given(
    taps=st.integers(min_value=1, max_value=4),
    delay=st.one_of(
        st.sampled_from([0, 1, 3599, 3600, 3601, 7200]),
        st.integers(min_value=0, max_value=7200),
    ),
    reopen=st.booleans(),
)
def test_property_32_drafts_save_once_and_expire_at_60_minutes(taps, delay, reopen):
    """**Validates: Requirements 11.3, 11.6, 11.7**"""
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "bot.db")
        store = Store(path)
        try:
            repo = RoutineRepo(store)
            draft = repo.create_draft(
                "d", "reminder", _daily(1), "x", BankScope("none"), START
            )
            if reopen:
                store.close()
                store = Store(path)
                repo = RoutineRepo(store)
            tap_at = START + timedelta(seconds=delay)
            results = [repo.save_draft(draft.id, tap_at) for _ in range(taps)]
            if delay <= 3600:
                assert results[0] is not None and results[0][1] is True
                assert all(r is not None and r[1] is False for r in results[1:])
                assert len({r[0].id for r in results}) == 1
                assert len(repo.list_routines()) == 1
                assert repo.get_draft(draft.id, tap_at) is not None
            else:
                assert all(r is None for r in results)
                assert repo.list_routines() == []
                assert repo.get_draft(draft.id, tap_at) is None
        finally:
            store.close()


# ------------------------------------------------------------ Property 33: edits
# Feature: daily-capture-routines-natural-ask, Property 33: Valid edits apply, invalid edits change nothing
# **Validates: Requirements 16.3, 16.4, 16.6**

_EDIT_VALID = {
    "schedule": st.integers(0, 23).map(lambda h: f"setiap hari jam {h:02d}:30"),
    "purpose": st.from_regex(r"[a-z]{3,20}( [a-z]{3,10}){0,3}", fullmatch=True),
    "name": st.from_regex(r"[A-Za-z]{3,20}", fullmatch=True),
    "banks": st.sampled_from(["alpha", "beta", "alpha, beta", "ALPHA", "semua"]),
}
_EDIT_INVALID = {
    "schedule": st.sampled_from(["blabla", "xyz qwerty", "jam dua puluh lima"]),
    "purpose": st.just("x" * 5000),
    "name": st.just("n" * 500),
    "banks": st.sampled_from(["zzz", "alpha, nonexistent"]),
}


@st.composite
def _edit_scenarios(draw):
    field = draw(st.sampled_from(["schedule", "purpose", "name", "banks"]))
    valid = draw(st.booleans())
    text = draw((_EDIT_VALID if valid else _EDIT_INVALID)[field])
    status = draw(st.sampled_from(["active", "paused", "done"]))
    return field, valid, text, status


@hsettings(max_examples=100, deadline=None)
@given(_edit_scenarios())
def test_property_33_valid_edits_apply_invalid_edits_change_nothing(scenario):
    from types import SimpleNamespace

    from app.routines.handlers import routine_input_handler
    from app.routines.schedule import next_occurrence
    from tests.conftest import FakeMessage

    field, valid, text, status = scenario

    class _Reader:
        async def discover_banks(self):
            return ("alpha", "beta")

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(str(Path(tmp) / "bot.db"))
        try:
            repo = RoutineRepo(store)
            clock = FakeClock(START)
            routine = repo.create_routine(
                "Awal", "memory", _once(date(2031, 1, 1), 1), "tanya apa saja",
                BankScope("list", ("alpha",)), START,
            )
            if status != "active":
                with store.transaction() as c:
                    c.execute(
                        "UPDATE routine SET status=?, next_run_at=NULL WHERE id=?",
                        (status, routine.id),
                    )
            before = repo.get_routine(routine.id)
            prompt_id = 777
            repo.put_prompt(prompt_id, "routine", str(routine.id), field, START)

            context = SimpleNamespace(
                application=SimpleNamespace(
                    bot_data={
                        "settings": SimpleNamespace(allowed_user_id=1, tz="Asia/Makassar"),
                        "routine_repo": repo,
                        "clock": clock,
                        "hindsight": _Reader(),
                    }
                )
            )
            message = FakeMessage(text, message_id=900, reply_to=prompt_id)
            update = SimpleNamespace(
                effective_message=message, effective_user=SimpleNamespace(id=1)
            )
            asyncio.run(routine_input_handler(update, context))

            after = repo.get_routine(routine.id)
            prompt = repo.get_prompt(prompt_id)
            others = [
                f for f in ("name", "purpose", "scope", "schedule", "status", "next_run_at")
                if f != {"banks": "scope"}.get(field, field)
            ]
            if not valid:
                for f in ("name", "purpose", "scope", "schedule", "status", "next_run_at", "kind"):
                    assert getattr(after, f) == getattr(before, f)
                assert prompt is not None and prompt.is_valid(START)
                return

            assert prompt is None
            if field == "schedule":
                spec = after.schedule
                assert spec.kind == "daily" and spec.time.minute == 30
                for f in ("name", "purpose", "scope"):
                    assert getattr(after, f) == getattr(before, f)
                if status == "paused":
                    assert after.status == "paused" and after.next_run_at is None
                else:  # active, or done once-routine with a future time reactivates
                    assert after.status == "active"
                    assert after.next_run_at == next_occurrence(spec, START)
                    assert after.next_run_at > START
            else:
                changed = {"purpose": "purpose", "name": "name", "banks": "scope"}[field]
                for f in others:
                    assert getattr(after, f) == getattr(before, f)
                if field == "banks":
                    expected = (
                        BankScope("all") if text == "semua"
                        else BankScope("list", tuple(
                            b for b in ("alpha", "beta") if b in text.lower()
                        ))
                    )
                    assert after.scope == expected
                else:
                    assert getattr(after, changed) == text.strip()
        finally:
            store.close()
