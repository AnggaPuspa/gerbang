"""Example tests for the LMS agent tools (task 5.2)."""
import asyncio
from datetime import datetime
from types import SimpleNamespace as NS

from app.agent.tools import Risk, ToolContext, validate_args
from app.agent.tools_lms import DISABLED, NO_DATA, NO_TASKS, build_lms_tools
from app.lms.format import LOCAL_TZ
from app.lms.models import Assignment, Course, ScheduleEntry
from app.lms.notify import SNOOZE_KEY
from app.lms.parse import parse_contents
from app.lms.store import LmsStore
from tests.lms_helpers import fixture

NOW = datetime(2025, 6, 9, 9, 0, tzinfo=LOCAL_TZ)  # Monday
NOW_TS = int(NOW.timestamp())
TOOLS = {t.name: t for t in build_lms_tools()}


class _Boom:
    def __getattr__(self, name):
        raise AssertionError(f"Moodle client touched: {name}")


class NoNetSync:
    """Sync fake: any client or sync method use fails the test."""

    def __init__(self, store):
        self.store = store
        self.client = _Boom()

    async def run_once(self):
        raise AssertionError("sync started")


def run(tool, bot_data, **args):
    ctx = ToolContext(bot_data=bot_data, bot=None, chat_id=1, now=NOW)
    return asyncio.run(TOOLS[tool].handler(ctx, args))


def seeded():
    s = LmsStore(":memory:")
    s.replace_courses([Course(11, "PW", "Pemrograman Web"), Course(12, "BD", "Basis Data")])
    s.replace_schedule([
        ScheduleEntry(11, "Pemrograman Web", 0, "08:00", "09:40", "Ruang A2.1"),
        ScheduleEntry(12, "Basis Data", 2, "10:00", "11:40", "Online"),
    ])
    s.replace_assignments([
        Assignment("assign:5", 11, "Pemrograman Web", "Tugas 1 API", NOW_TS + 30 * 3600),
        Assignment("assign:6", 12, "Basis Data", "Laporan ERD", NOW_TS + 5 * 86400),
        Assignment("assign:1", 12, "Basis Data", "Lama", NOW_TS - 10),
    ])
    s.upsert_materials(parse_contents(Course(11, "PW", "Pemrograman Web"), fixture("contents")), 5, baseline=True)
    s.set_state("last_ok_ts", str(NOW_TS))
    s.set_state("last_sync_ts", str(NOW_TS))
    s.set_state("last_status", "ok")
    return s


def with_store(fn, populate=True):
    s = seeded() if populate else LmsStore(":memory:")
    try:
        fn(s, {"lms_sync": NoNetSync(s)})
    finally:
        s.close()


def test_registry_shape():
    assert set(TOOLS) == {"lms_jadwal", "lms_tugas", "lms_materi", "lms_status"}
    for t in TOOLS.values():
        assert t.risk is Risk.READ and t.group == "lms" and t.status
        assert t.schema["type"] == "object" and t.schema["properties"]
        assert validate_args(t.schema, {"query": "x"})[1] is None


def test_disabled_everywhere():
    for name in TOOLS:
        assert run(name, {}, query="x") == DISABLED


def test_no_data():
    def check(s, bd):
        for name in ("lms_jadwal", "lms_tugas", "lms_materi"):
            assert run(name, bd, query="x") == NO_DATA
        status = run("lms_status", bd)
        assert NO_DATA in status and "belum pernah" in status
    with_store(check, populate=False)


def test_jadwal_today_tomorrow_week_and_weekday():
    def check(s, bd):
        today = run("lms_jadwal", bd, day="hari ini")
        assert "Senin, 9 Juni 2025" in today and "Pemrograman Web" in today
        assert "Basis Data" not in today
        assert run("lms_jadwal", bd) == today
        tomorrow = run("lms_jadwal", bd, day="besok")
        assert "Selasa, 10 Juni 2025" in tomorrow and "Tidak ada jadwal" in tomorrow
        week = run("lms_jadwal", bd, day="minggu")
        assert "Pemrograman Web" in week and "Basis Data" in week and "9 Juni 2025" in week
        rabu = run("lms_jadwal", bd, day="rabu")
        assert "Rabu, 11 Juni 2025" in rabu and "Basis Data" in rabu
        assert "tidak dikenal" in run("lms_jadwal", bd, day="xyz")
    with_store(check)


def test_tugas_lists_pending_with_absolute_deadline():
    def check(s, bd):
        out = run("lms_tugas", bd)
        assert "Tugas 1 API" in out and "Laporan ERD" in out and "Lama" not in out
        assert "Selasa, 10 Juni 2025 15:00 WITA" in out
        assert "jam lagi" in out and "hari lagi" in out
        assert "<" not in out
    with_store(check)


def test_tugas_within_days_filter_and_empty():
    def check(s, bd):
        out = run("lms_tugas", bd, within_days=2)
        assert "Tugas 1 API" in out and "Laporan ERD" not in out
        assert run("lms_tugas", bd, within_days=7).count("Deadline:") == 2
        s.replace_assignments([])
        assert run("lms_tugas", bd) == NO_TASKS
    with_store(check)


def test_tugas_within_days_nothing():
    def check(s, bd):
        s.replace_assignments([Assignment("a", 11, "PW", "Jauh", NOW_TS + 20 * 86400)])
        out = run("lms_tugas", bd, within_days=3)
        assert out.startswith(NO_TASKS) and "3 hari" in out
    with_store(check)


def test_materi_search_and_cap():
    def check(s, bd):
        out = run("lms_materi", bd, query="silabus")
        assert "Silabus" in out and "<" not in out
        assert "Nggak ada materi" in run("lms_materi", bd, query="zzzqqq")
        assert run("lms_materi", bd, query="").startswith("📚 Materi terbaru")
        lines = [ln for ln in run("lms_materi", bd, query="").split("\n") if ln.startswith("•")]
        assert 0 < len(lines) <= 10
    with_store(check)


def test_materi_more_than_cap():
    def check(s, bd):
        from app.lms.models import Material
        mats = [Material(f"11:{i}:/f{i}.pdf", 11, "Pemrograman Web", "S", f"Modul {i}", "resource", f"f{i}.pdf") for i in range(15)]
        s.upsert_materials(mats, 7, baseline=True)
        out = run("lms_materi", bd, query="modul")
        assert len([ln for ln in out.split("\n") if ln.startswith("•")]) == 10
        total = len([r for r in s.list_materials() if "modul" in (r["module_name"] + r["file_name"]).lower()])
        assert total > 10 and f"dan {total - 10} lagi" in out
    with_store(check)


def test_status_counts_and_snooze():
    def check(s, bd):
        out = run("lms_status", bd, note="x")
        assert "Senin, 9 Juni 2025 09:00 WITA" in out and "2 tugas pending" in out
        assert "Notifikasi: aktif" in out and "<" not in out
        s.set_state(SNOOZE_KEY, str(NOW_TS + 3 * 3600))
        out = run("lms_status", bd)
        assert "dijeda sampai Senin, 9 Juni 2025 12:00 WITA" in out
        s.set_state("last_status", "token_error")
        assert "token" in run("lms_status", bd)
    with_store(check)


def test_no_client_touched():
    # NoNetSync raises on client access or run_once; reaching here for all tools proves it.
    def check(s, bd):
        for name in TOOLS:
            run(name, bd, query="a")
        assert isinstance(bd["lms_sync"].client, _Boom)
    with_store(check)

