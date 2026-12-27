"""Routine kind ``lms``: model, parser, bot.db migration, runner and seed."""
import asyncio
import sqlite3
from datetime import datetime, time, timezone
from types import SimpleNamespace as NS

import pytest

from app import texts
from app.lms.config import LmsConfig
from app.lms.format import LOCAL_TZ
from app.lms.models import Assignment, ScheduleEntry
from app.lms.store import LmsStore
from app.routines import ui
from app.routines.engine import RoutineEngine
from app.routines.model import BankScope, ScheduleSpec, validate_routine
from app.routines.parser import Draft, parse_router_reply, parse_routine_text
from app.routines.repo import RoutineRepo
from app.routines.runner import RoutineRunner
from app.routines.seed import SEED_LMS_FLAG, seed_default_routines
from app.store import Store
from tests.conftest import FakeClock

START = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)
NOW = datetime(2025, 6, 4, 10, 0, tzinfo=timezone.utc)
SPEC = ScheduleSpec("daily", "Asia/Makassar", time(7, 30))


def run(c):
    return asyncio.run(c)


def test_validate_lms_like_brief():
    none = BankScope("none")
    assert validate_routine("Digest LMS", "lms", SPEC, "", none) == []
    assert "purpose" in validate_routine("Digest LMS", "lms", SPEC, "x", none)
    assert "scope" in validate_routine("Digest LMS", "lms", SPEC, "", BankScope("all"))
    assert "kind" in validate_routine("n", "bogus", SPEC, "", none)


@pytest.mark.parametrize("text", [
    "setiap hari jam 7.30 digest lms",
    "tiap hari jam 07:30 ringkasan kuliah",
    "setiap hari jam 7 pagi jadwal dan tugas",
    "setiap hari jam 6 brief kuliah",
])
def test_parser_selects_lms_kind(text):
    d = parse_routine_text(text, NOW, "Asia/Makassar", ["personal"])
    assert isinstance(d, Draft) and d.kind == "lms" and d.purpose == "" and d.name == "Digest LMS"


def test_parser_keeps_other_kinds():
    d = parse_routine_text("setiap hari jam 7 ingatkan aku tugas lms", NOW, "Asia/Makassar", [])
    assert isinstance(d, Draft) and d.kind == "reminder"
    d = parse_routine_text("setiap hari jam 7 brief sistem", NOW, "Asia/Makassar", [])
    assert d.kind == "brief"


def test_router_reply_accepts_lms():
    reply = '{"kind": "lms", "name": "", "purpose": "", "schedule": {"kind": "daily", "time": "07:30", "tz": "Asia/Makassar"}, "banks": null}'
    d = parse_router_reply(reply, NOW, "Asia/Makassar", [])
    assert isinstance(d, Draft) and d.kind == "lms" and d.name == "Digest LMS"


def test_edit_menu_for_lms_has_schedule_and_name_only():
    assert ui.edit_fields_for("lms") == ["j", "n"]


def test_new_store_accepts_lms_and_old_db_is_migrated(tmp_path):
    fresh = Store(str(tmp_path / "fresh.db"))
    RoutineRepo(fresh).create_routine("Digest", "lms", SPEC, "", BankScope("none"), START)
    fresh.close()

    path = tmp_path / "bot.db"
    old = Store(str(path))
    repo = RoutineRepo(old)
    r1 = repo.create_routine("Brief", "brief", SPEC, "", BankScope("none"), START)
    r2 = repo.create_routine("Ingat", "reminder", SPEC, "minum", BankScope("none"), START, status="paused")
    old.close()
    # Simulate a database created before this feature: CHECK without 'lms'.
    conn = sqlite3.connect(path)
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='routine'").fetchone()[0]
    conn.execute("PRAGMA writable_schema=ON")
    conn.execute("UPDATE sqlite_master SET sql=? WHERE name='routine'", (sql.replace(",'lms'", ""),))
    conn.execute("PRAGMA writable_schema=OFF")
    conn.commit()
    conn.close()
    conn = sqlite3.connect(path)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO routine (name, kind, sched_kind, sched_tz, sched_time, bank_scope, status, next_run_at, created_at, updated_at)"
            " VALUES ('x','lms','daily','UTC','07:30','none','active',1,1,1)"
        )
    conn.close()

    migrated = Store(str(path))
    repo = RoutineRepo(migrated)
    assert [r.name for r in repo.list_routines()] == ["Brief", "Ingat"]  # rows kept
    assert repo.get_routine(r2.id).status == "paused"
    repo.create_routine("Digest", "lms", SPEC, "", BankScope("none"), START)
    assert (tmp_path / "bot.db.pre-lms.bak").exists()
    assert migrated._conn.execute("PRAGMA user_version").fetchone()[0] == 5
    assert migrated._conn.execute("PRAGMA foreign_key_check").fetchall() == []
    migrated.close()
    again = Store(str(path))  # idempotent
    assert len(RoutineRepo(again).list_routines()) == 3
    again.close()


class Bot:
    def __init__(self):
        self.texts = []

    async def send_message(self, chat_id, text, **kw):
        self.texts.append(text)
        return object()


def runner_env(tmp_path, with_lms=True):
    store = Store(str(tmp_path / "bot.db"))
    repo = RoutineRepo(store)
    clock = FakeClock(datetime(2025, 6, 9, 1, 0, tzinfo=timezone.utc))  # Monday 09:00 WITA
    bot = Bot()
    runner = RoutineRunner(repo, store, None, None, None, bot, 42, clock)
    if with_lms:
        lms = LmsStore(":memory:")
        lms.replace_schedule([ScheduleEntry(1, "Pemrograman Web", 0, "08:00", "09:40", "A2.1")])
        now_ts = int(clock.now().timestamp())
        lms.replace_assignments([Assignment("a:1", 1, "Pemrograman Web", "Tugas API", now_ts + 7200)])
        runner.lms_sync = NS(store=lms)
    routine = repo.create_routine("Digest LMS", "lms", SPEC, "", BankScope("none"), clock.now())
    return store, repo, runner, bot, routine


def test_runner_sends_digest(tmp_path):
    store, repo, runner, bot, routine = runner_env(tmp_path)

    async def go():
        runner.start()
        assert runner.request_manual(routine)
        await runner.drain()
        await runner.stop()

    run(go())
    assert len(bot.texts) == 1
    out = bot.texts[0]
    assert out.startswith("Digest LMS")
    assert "Senin, 9 Juni 2025" in out and "Pemrograman Web" in out and "Tugas API" in out
    store.close()


def test_runner_digest_without_lms_sends_notice(tmp_path):
    store, repo, runner, bot, routine = runner_env(tmp_path, with_lms=False)

    async def go():
        runner.start()
        runner.request_manual(routine)
        await runner.drain()
        await runner.stop()

    run(go())
    assert texts.LMS_DISABLED in bot.texts[0]
    store.close()


def test_engine_runs_lms_routine_on_schedule(tmp_path):
    store, repo, runner, bot, routine = runner_env(tmp_path)
    clock = runner._clock
    engine = RoutineEngine(repo, store, runner, bot, 42, clock, 15)

    async def go():
        runner.start()
        clock.set(datetime(2025, 6, 9, 23, 31, tzinfo=timezone.utc))  # Tue 07:31 WITA, daily 07:30
        await engine.tick()
        await runner.drain()
        await runner.stop()

    run(go())
    assert any("Ringkasan kuliah" in t for t in bot.texts)
    assert repo.get_run_state(routine.id, datetime(2025, 6, 9, 23, 30, tzinfo=timezone.utc)) == "sent"
    store.close()


def test_seed_lms_paused_only_when_enabled(tmp_path):
    store = Store(str(tmp_path / "bot.db"))
    repo = RoutineRepo(store)
    clock = FakeClock(START)
    base = dict(study_refresher_time="07:00", study_refresher_enabled=False,
                morning_brief_time="07:00", morning_brief_enabled=False)
    seed_default_routines(repo, NS(**base, lms=LmsConfig()), clock, env={})
    assert [r.name for r in repo.list_routines()] == ["Refresher pagi", "Brief pagi"]
    on = NS(**base, lms=LmsConfig(token="t"))
    seed_default_routines(repo, on, clock, env={})
    digest = [r for r in repo.list_routines() if r.kind == "lms"]
    assert len(digest) == 1 and digest[0].status == "paused" and digest[0].schedule.time == time(7, 30)
    seed_default_routines(repo, on, clock, env={})  # idempotent
    assert len([r for r in repo.list_routines() if r.kind == "lms"]) == 1
    store.close()
