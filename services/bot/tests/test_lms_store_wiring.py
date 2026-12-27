import asyncio
from types import SimpleNamespace

from app.config import Settings
from app.lms.models import Assignment, Course, ScheduleEntry
from app.lms.store import MIGRATIONS, LmsStore
from app.main import _setup_lms
from app.scheduler import LMS_SYNC_JOB_ID, build_scheduler
from tests.conftest import FakeClock

BASE = {"TELEGRAM_BOT_TOKEN": "tg", "TELEGRAM_ALLOWED_USER_ID": "1"}


def test_store_roundtrip_and_version(tmp_path):
    path = str(tmp_path / "sub" / "lms.db")
    s = LmsStore(path)
    assert s.schema_version == len(MIGRATIONS)
    s.replace_courses([Course(2, "B", "Beta"), Course(1, "A", "Alpha")])
    s.replace_assignments([Assignment("x", 1, "Alpha", "T", 5)])
    s.replace_schedule([ScheduleEntry(1, "Alpha", 2, "08:00", "09:00", "R"), ScheduleEntry(1, "Alpha", 0, "07:00", "", "")])
    s.close()
    s = LmsStore(path)  # reopen: no re-migration errors
    assert [c.fullname for c in s.list_courses()] == ["Alpha", "Beta"]
    assert s.list_assignments()[0].name == "T"
    assert [e.day for e in s.list_schedule()] == [0, 2]
    assert [e.day for e in s.list_schedule(2)] == [2]


def test_ledger_claim_release_prune():
    s = LmsStore(":memory:")
    assert s.claim("a", "new", 10, 1)
    assert not s.claim("a", "new", 10, 2)
    assert s.claim("a", "new", 11, 2)  # different deadline is a different key
    s.release("a", "new", 10)
    assert not s.is_claimed("a", "new", 10)
    assert s.prune_ledger(100) == 1


def _app():
    return SimpleNamespace(bot_data={}, bot=SimpleNamespace())


def test_setup_lms_disabled_without_token():
    app = _app()
    settings = Settings.from_env(BASE)
    _setup_lms(app, settings, FakeClock())
    assert "lms_sync" not in app.bot_data
    sched = build_scheduler(app, settings)
    assert sched.get_job(LMS_SYNC_JOB_ID) is None


def test_setup_lms_enabled_registers_job(tmp_path):
    app = _app()
    settings = Settings.from_env({**BASE, "LMS_ENABLED": "true", "LMS_BASE_URL": "https://lms.example.com", "LMS_WS_TOKEN": "t", "LMS_DB_PATH": str(tmp_path / "lms.db")})
    _setup_lms(app, settings, FakeClock())
    assert app.bot_data["lms_sync"].config.enabled
    sched = build_scheduler(app, settings)
    assert sched.get_job(LMS_SYNC_JOB_ID) is not None
    asyncio.run(app.bot_data["lms_sync"].aclose())
