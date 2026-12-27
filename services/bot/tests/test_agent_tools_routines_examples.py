"""Example tests for the routine tools (task 7.3, Requirement 8)."""
from __future__ import annotations

import asyncio
import functools
import inspect
import json
import time as _time
from datetime import datetime, timezone

import pytest

from app.agent.tools import Risk, ToolContext, ToolOutcome, ToolRegistry
from app.agent.tools_routines import build_routine_tools
from app.routines.engine import RoutineEngine
from app.routines.repo import RoutineRepo
from app.store import Store
from tests.conftest import FakeBot, FakeClock

# 2030-01-01 00:00 UTC = 08:00 WITA, a Tuesday.
START = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)


def sync(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        return asyncio.run(fn(*a, **kw))

    wrapper.__signature__ = inspect.signature(fn)
    return wrapper


class FakeRunner:
    def __init__(self) -> None:
        self.manual: list[int] = []
        self.busy = False

    def enqueue(self, *a, **kw):
        pass

    def enqueue_missed_notice(self, *a, **kw):
        pass

    def request_manual(self, routine) -> bool:
        if self.busy:
            return False
        self.manual.append(routine.id)
        return True


class Env:
    def __init__(self, path) -> None:
        self.path = str(path)
        self.store = Store(self.path)
        self.clock = FakeClock(START)
        self.repo = RoutineRepo(self.store)
        self.runner = FakeRunner()
        self.engine = RoutineEngine(self.repo, self.store, self.runner, FakeBot(), 42, self.clock, 15)
        self.registry = ToolRegistry()
        self.bot_data = {
            "routine_repo": self.repo,
            "routine_engine": self.engine,
            "routine_runner": self.runner,
            "clock": self.clock,
        }
        for tool in build_routine_tools():
            self.registry.register(tool)
        self.ctx = ToolContext(self.bot_data, None, 42, START)

    async def call(self, name: str, args: dict) -> ToolOutcome:
        return await self.registry.execute(
            self.ctx, name, json.dumps(args),
            deadline=_time.monotonic() + 30, tool_timeout=10, output_chars=4000,
        )

    async def text(self, name: str, args: dict) -> str:
        out = await self.call(name, args)
        assert out.kind == "result", out
        return out.text


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path / "state" / "bot.db")
    try:
        yield e
    finally:
        e.store.close()


def _daily(**over):
    base = {
        "name": "Sarapan", "kind": "reminder",
        "schedule": {"type": "daily", "time": "09:00"}, "prompt": "Sarapan dulu",
    }
    base.update(over)
    return base


@sync
async def test_create_daily_reminder(env):
    text = await env.text("routine_create", _daily())
    assert text.startswith('Rutinitas #1 "Sarapan" dibuat. Jadwal: Tiap hari jam 09:00 WITA. Berikutnya: ')
    r = env.repo.get_routine(1)
    assert r.kind == "reminder" and r.schedule.tz == "Asia/Makassar"
    assert r.scope.kind == "none" and r.purpose == "Sarapan dulu"


@sync
async def test_create_weekly_agent_converts_weekdays(env):
    args = _daily(kind="agent", name="Rekap", schedule={"type": "weekly", "time": "07:30", "weekdays": [1, 5, 7]})
    text = await env.text("routine_create", args)
    assert "dibuat" in text
    r = env.repo.get_routine(1)
    assert r.kind == "agent"
    assert r.schedule.weekdays == frozenset({0, 4, 6})  # Monday=0 in the model


@sync
async def test_create_once_future_and_dot_time(env):
    args = _daily(schedule={"type": "once", "time": "9.05", "date": "2030-01-02"})
    text = await env.text("routine_create", args)
    assert "dibuat" in text
    r = env.repo.get_routine(1)
    assert r.schedule.time.hour == 9 and r.schedule.time.minute == 5
    assert "09:05" in text


@sync
async def test_hh_dot_mm_normalized_for_daily(env):
    text = await env.text("routine_create", _daily(schedule={"type": "daily", "time": "21.30"}))
    assert "21:30" in text


@sync
async def test_once_in_past_is_error(env):
    args = _daily(schedule={"type": "once", "time": "07:00", "date": "2030-01-01"})  # 07:00 WITA < now
    assert await env.text("routine_create", args) == "Error: waktu sudah lewat"
    assert env.repo.list_routines() == []


@sync
async def test_validation_errors_are_readable(env):
    t = await env.text("routine_create", _daily(schedule={"type": "weekly", "time": "09:00"}))
    assert t.startswith("Error: ") and "weekdays" in t and "1 sampai 7" in t
    t = await env.text("routine_create", _daily(schedule={"type": "once", "time": "09:00"}))
    assert t.startswith("Error: ") and "date" in t
    t = await env.text("routine_create", _daily(schedule={"type": "daily", "time": "25:00"}))
    assert t.startswith("Error: ") and "HH:MM" in t
    t = await env.text("routine_create", _daily(schedule={"type": "daily", "time": "09:00", "timezone": "Mars/Base"}))
    assert t.startswith("Error: ") and "zona waktu" in t
    t = await env.text("routine_create", _daily(prompt="   "))
    assert t.startswith("Error: ") and "prompt" in t
    t = await env.text("routine_create", _daily(name="x" * 61))
    assert t.startswith("Error: ") and "name" in t
    out = await env.call("routine_create", _daily(kind="memory"))
    assert out.kind == "error"  # enum rejected by the registry
    assert env.repo.list_routines() == []


@sync
async def test_limit_20(env):
    for i in range(20):
        assert "dibuat" in await env.text("routine_create", _daily(name=f"r{i}"))
    assert await env.text("routine_create", _daily(name="extra")) == "Error: batas 20 rutinitas tercapai"
    assert len(env.repo.list_routines()) == 20


@sync
async def test_update_name_prompt_and_schedule(env):
    await env.text("routine_create", _daily())
    t = await env.text("routine_update", {"id": 1, "name": "Makan pagi", "prompt": "Makan!",
                                          "schedule": {"type": "daily", "time": "10:00"}})
    assert "diubah" in t and "10:00" in t
    r = env.repo.get_routine(1)
    assert (r.name, r.purpose) == ("Makan pagi", "Makan!")
    assert r.next_run_at == datetime(2030, 1, 1, 2, 0, tzinfo=timezone.utc)
    assert (await env.text("routine_update", {"id": 1})).startswith("Error:")
    assert await env.text("routine_update", {"id": 99, "name": "x"}) == "Error: rutinitas tidak ditemukan"


@sync
async def test_update_past_once_rejected_and_done_reactivated(env):
    await env.text("routine_create", _daily(schedule={"type": "once", "time": "09:00", "date": "2030-01-02"}))
    t = await env.text("routine_update", {"id": 1, "schedule": {"type": "once", "time": "07:00", "date": "2030-01-01"}})
    assert t == "Error: waktu sudah lewat"
    env.repo.update_routine(1, env.clock.now(), status="done", next_run_at=None)
    t = await env.text("routine_update", {"id": 1, "schedule": {"type": "once", "time": "12:00", "date": "2030-01-05"}})
    assert "diubah" in t
    r = env.repo.get_routine(1)
    assert r.status == "active" and r.next_run_at is not None


@sync
async def test_update_paused_stays_paused(env):
    await env.text("routine_create", _daily())
    await env.text("routine_pause", {"id": 1})
    await env.text("routine_update", {"id": 1, "schedule": {"type": "daily", "time": "11:00"}})
    r = env.repo.get_routine(1)
    assert r.status == "paused" and r.next_run_at is None


@sync
async def test_pause_and_resume(env):
    await env.text("routine_create", _daily())
    assert "dijeda" in await env.text("routine_pause", {"id": 1})
    assert env.repo.get_routine(1).status == "paused"
    t = await env.text("routine_resume", {"id": 1})
    assert "dilanjutkan" in t and "Berikutnya" in t
    assert env.repo.get_routine(1).status == "active"


@sync
async def test_resume_elapsed_once_stays_paused(env):
    await env.text("routine_create", _daily(schedule={"type": "once", "time": "09:00", "date": "2030-01-01"}))
    await env.text("routine_pause", {"id": 1})
    env.clock.advance(hours=5)
    t = await env.text("routine_resume", {"id": 1})
    assert t.startswith("Error:") and "sudah lewat" in t
    assert env.repo.get_routine(1).status == "paused"


@sync
async def test_run_now(env):
    await env.text("routine_create", _daily())
    assert await env.text("routine_run_now", {"id": 1}) == "Dijalankan sekarang, hasilnya dikirim ke chat."
    assert env.runner.manual == [1]
    env.runner.busy = True
    assert await env.text("routine_run_now", {"id": 1}) == "Sedang berjalan."


@sync
async def test_delete_needs_confirmation_then_deletes(env):
    registry = ToolRegistry()
    for tool in build_routine_tools(env.bot_data):
        registry.register(tool)
    await env.text("routine_create", _daily())
    out = await registry.execute(env.ctx, "routine_delete", json.dumps({"id": 1}),
                                 deadline=_time.monotonic() + 30, tool_timeout=10, output_chars=1000)
    assert out.kind == "confirm"
    assert out.pending.summary == "Hapus rutinitas #1 Sarapan"
    assert env.repo.get_routine(1) is not None
    done = await registry.run_confirmed(env.ctx, "routine_delete", out.pending.args,
                                        tool_timeout=10, output_chars=1000)
    assert done.kind == "result" and "dihapus" in done.text
    assert env.repo.get_routine(1) is None
    again = await registry.run_confirmed(env.ctx, "routine_delete", {"id": 1}, tool_timeout=10, output_chars=1000)
    assert again.text == "Error: rutinitas tidak ditemukan"


@sync
async def test_delete_describe_tolerates_missing_id(env):
    tools = {t.name: t for t in build_routine_tools(env.bot_data)}
    assert tools["routine_delete"].describe({"id": 77}) == "Hapus rutinitas #77"
    assert build_routine_tools()[-1].describe({"id": 5}) == "Hapus rutinitas #5"


@sync
async def test_list_output(env):
    assert await env.text("routine_list", {}) == "Belum ada rutinitas."
    await env.text("routine_create", _daily())
    await env.text("routine_create", _daily(name="Rekap", kind="agent",
                                            schedule={"type": "weekly", "time": "07:30", "weekdays": [1, 2]}))
    await env.text("routine_pause", {"id": 2})
    lines = (await env.text("routine_list", {"note": "x"})).splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("#1 🟢 Sarapan | reminder | Tiap hari jam 09:00 WITA | berikutnya: Hari ini")
    assert lines[1].startswith("#2 ⏸") and "agent" in lines[1] and lines[1].endswith("berikutnya: -")


@sync
async def test_unknown_and_invalid_ids(env):
    for name in ("routine_update", "routine_pause", "routine_resume", "routine_run_now"):
        args = {"id": 42, "name": "x"} if name == "routine_update" else {"id": 42}
        assert await env.text(name, args) == "Error: rutinitas tidak ditemukan"
    assert (await env.call("routine_pause", {"id": 0})).kind == "error"
    assert (await env.call("routine_pause", {"id": "1"})).kind == "error"


def test_tool_metadata():
    tools = {t.name: t for t in build_routine_tools()}
    assert set(tools) == {"routine_list", "routine_create", "routine_update", "routine_pause",
                          "routine_resume", "routine_run_now", "routine_delete"}
    for t in tools.values():
        assert t.group == "routine" and t.status and t.schema["properties"]
    assert tools["routine_list"].risk is Risk.READ
    assert tools["routine_delete"].risk is Risk.DESTRUCTIVE
    assert tools["routine_create"].schema["properties"]["kind"]["enum"] == ["agent", "reminder"]


@sync
async def test_restart_persistence(tmp_path):
    first = Env(tmp_path / "state" / "bot.db")
    try:
        await first.text("routine_create", _daily(kind="agent", name="Rekap"))
    finally:
        first.store.close()
    second = Env(tmp_path / "state" / "bot.db")
    try:
        text = await second.text("routine_list", {})
        assert "#1 🟢 Rekap | agent" in text
    finally:
        second.store.close()
