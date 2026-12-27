"""Property 30 (task 13.8): runner isolation, bounded Telegram retries, manual runs.

Requirements 15.1-15.5, 19.8, 19.15.
"""
from __future__ import annotations

import asyncio
import tempfile
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from hypothesis import given, settings as hsettings, strategies as st
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TimedOut

from app.routines.engine import RoutineEngine
from app.routines.model import BankScope, ScheduleSpec
from app.routines.repo import RoutineRepo
from app.routines.runner import RETRY_BUDGET_SECONDS, RoutineRunner
from app.store import Store
from tests.conftest import FakeClock

START = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)

TEMPORARY = [
    lambda: RetryAfter(5),
    lambda: RetryAfter(1000),  # capped by the runner
    lambda: TimedOut("t"),
    lambda: NetworkError("n"),
]
PERMANENT = [lambda: BadRequest("b"), lambda: Forbidden("f")]


class ScriptedBot:
    """Raises the scripted errors in order for the first calls, then succeeds."""

    def __init__(self, errors=()):
        self.errors = list(errors)
        self.attempts = 0
        self.texts: list[str] = []

    async def send_message(self, chat_id, text, **kw):
        self.attempts += 1
        self.texts.append(text)
        if self.errors:
            raise self.errors.pop(0)
        return object()


class RoutedBot:
    """Fails permanently or temporarily for texts that mention a failing name."""

    def __init__(self, failing: dict[str, type]):
        self.failing = failing
        self.processed: list[str] = []
        self.delivered: list[str] = []

    async def send_message(self, chat_id, text, **kw):
        for name, exc_type in self.failing.items():
            if name in text:
                if name not in self.processed:
                    self.processed.append(name)
                raise exc_type("x") if exc_type is not TimedOut else TimedOut("x")
        self.delivered.append(text)
        return object()


def _make_runner(repo, store, bot, clock, sleeps):
    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    return RoutineRunner(repo, store, None, None, None, bot, 42, clock, sleep=fake_sleep)


def _daily(hour: int) -> ScheduleSpec:
    return ScheduleSpec(kind="daily", tz="UTC", time=time(hour, 0))


# ---------------------------------------------------------------- retries

@hsettings(max_examples=100, deadline=None)
@given(
    n_errors=st.integers(0, 8),
    kinds=st.lists(st.integers(0, len(TEMPORARY) - 1), min_size=8, max_size=8),
)
def test_property_30_temporary_errors_retry_at_most_three_times(n_errors, kinds):
    """**Validates: Requirements 19.8, 19.15**"""
    async def go():
        bot = ScriptedBot([TEMPORARY[kinds[i]]() for i in range(n_errors)])
        sleeps: list[float] = []
        runner = _make_runner(None, None, bot, FakeClock(START), sleeps)
        if n_errors <= 3:
            await runner._send("hi")
            assert bot.attempts == n_errors + 1
            assert len(sleeps) == n_errors
        else:
            try:
                await runner._send("hi")
            except (RetryAfter, TimedOut, NetworkError):
                pass
            else:
                raise AssertionError("expected the send to fail")
            assert bot.attempts == 4 and len(sleeps) == 3
        assert sum(sleeps) <= RETRY_BUDGET_SECONDS

    asyncio.run(go())


@hsettings(max_examples=30, deadline=None)
@given(
    prior=st.integers(0, 3),
    which=st.integers(0, len(PERMANENT) - 1),
)
def test_property_30_permanent_errors_fail_without_retry(prior, which):
    """**Validates: Requirements 19.15**"""
    async def go():
        errs = [TEMPORARY[2]() for _ in range(prior)] + [PERMANENT[which]()]
        bot = ScriptedBot(errs)
        sleeps: list[float] = []
        runner = _make_runner(None, None, bot, FakeClock(START), sleeps)
        try:
            await runner._send("hi")
        except (BadRequest, Forbidden):
            pass
        else:
            raise AssertionError("expected permanent failure")
        assert bot.attempts == prior + 1 and len(sleeps) == prior

    asyncio.run(go())


# -------------------------------------------------------------- isolation

@hsettings(max_examples=40, deadline=None)
@given(
    outcomes=st.lists(st.sampled_from(["ok", "forbidden", "timeout"]), min_size=1, max_size=6)
)
def test_property_30_failure_does_not_stop_other_routines(outcomes):
    """**Validates: Requirements 19.8**"""
    async def go(tmp):
        store = Store(str(Path(tmp) / "bot.db"))
        clock = FakeClock(START)
        repo = RoutineRepo(store)
        names = [f"rt{i}x" for i in range(len(outcomes))]
        for name in names:
            repo.create_routine(name, "reminder", _daily(1), "p", BankScope("none"), clock.now())
        failing = {
            n: (Forbidden if o == "forbidden" else TimedOut)
            for n, o in zip(names, outcomes)
            if o != "ok"
        }
        bot = RoutedBot(failing)
        sleeps: list[float] = []
        runner = _make_runner(repo, store, bot, clock, sleeps)
        engine = RoutineEngine(repo, store, runner, bot, 42, clock, 15)
        runner.start()
        clock.advance(hours=1, seconds=10)
        await engine.tick()
        await runner.drain()
        await runner.stop()

        routines = {r.name: r for r in repo.list_routines()}
        for name, outcome in zip(names, outcomes):
            r = routines[name]
            state = repo.get_run_state(r.id, START + timedelta(hours=1))
            assert state == ("sent" if outcome == "ok" else "failed")
        ok_names = [n for n, o in zip(names, outcomes) if o == "ok"]
        # successful routines were delivered in due order, despite earlier failures
        delivered = [n for t in bot.delivered for n in ok_names if n in t]
        assert delivered == ok_names
        # failures are processed in due order too
        assert bot.processed == [n for n in names if n in failing]

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        asyncio.run(go(tmp))


# ------------------------------------------------------------ manual runs

def _snapshot(store, repo, routine_id):
    with store.transaction() as c:
        runs = [tuple(r) for r in c.execute("SELECT * FROM routine_run ORDER BY 1, 2").fetchall()]
    return repo.get_routine(routine_id), runs


@hsettings(max_examples=30, deadline=None)
@given(mode=st.sampled_from(["active", "paused", "done"]), fail=st.booleans())
def test_manual_run_leaves_routine_and_run_log_unchanged(mode, fail):
    """**Validates: Requirements 15.2, 19.8**"""
    async def go(tmp):
        store = Store(str(Path(tmp) / "bot.db"))
        clock = FakeClock(START)
        repo = RoutineRepo(store)
        if mode == "done":
            spec = ScheduleSpec(
                kind="once", tz="UTC", time=time(1, 0), date=date(2030, 1, 1)
            )
        else:
            spec = _daily(1)
        r = repo.create_routine("man1x", "reminder", spec, "p", BankScope("none"), clock.now())
        bot = RoutedBot({"man1x": Forbidden} if fail else {})
        sleeps: list[float] = []
        runner = _make_runner(repo, store, bot, clock, sleeps)
        engine = RoutineEngine(repo, store, runner, bot, 42, clock, 15)
        runner.start()
        if mode == "done":
            clock.advance(hours=1, seconds=10)
            await engine.tick()
            await runner.drain()
            assert repo.get_routine(r.id).status == "done"
        elif mode == "paused":
            engine.pause(r.id)
        before = _snapshot(store, repo, r.id)
        current = repo.get_routine(r.id)

        assert runner.request_manual(current) is True
        # a second tap while the first is queued or running is refused (15.5)
        assert runner.request_manual(current) is False
        assert runner.is_running(r.id)
        await runner.drain()
        assert not runner.is_running(r.id)
        assert _snapshot(store, repo, r.id) == before
        assert bot.processed == (["man1x"] if fail else [])
        if not fail:
            assert any("man1x" in t and "manual" in t for t in bot.delivered)
        # once finished, a new manual run is accepted again
        assert runner.request_manual(current) is True
        await runner.drain()
        assert _snapshot(store, repo, r.id) == before
        await runner.stop()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        asyncio.run(go(tmp))
