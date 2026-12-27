"""/jadwal /tugas /materi /lms, help text, digest and /ask context injection."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

from telegram.ext import CommandHandler

from app import texts
from app.config import Settings
from app.lms import commands, views
from app.lms.format import LOCAL_TZ
from app.lms.models import Assignment, Course, ScheduleEntry
from app.lms.notify import SNOOZE_KEY
from app.lms.parse import parse_contents
from app.lms.store import LmsStore
from app.main import register_handlers
from app.ui import copy
from app.memory import ask
from app.memory.hindsight import Fact
from tests.conftest import FakeClock
from tests.lms_helpers import fixture
from tests.test_ask import FakeReader, FakeRouter

NOW = datetime(2025, 6, 9, 9, 0, tzinfo=LOCAL_TZ)  # Monday
NOW_TS = int(NOW.timestamp())


def run(c):
    return asyncio.run(c)


class Msg:
    def __init__(self, text):
        self.text = text
        self.sent = []

    async def reply_text(self, text, **kw):
        self.sent.append(text)
        return NS(message_id=len(self.sent))


class FakeSync:
    def __init__(self, store, result=None):
        self.store = store
        self.config = NS(quiet_start="22:00", quiet_end="06:00", materi_download_enabled=False, keepalive_enabled=True)
        self.result = result
        self.calls = 0

    async def run_once(self):
        self.calls += 1
        return self.result


def seeded():
    s = LmsStore(":memory:")
    s.replace_courses([Course(11, "PW", "Pemrograman Web"), Course(12, "BD", "Basis Data")])
    s.replace_schedule([
        ScheduleEntry(11, "Pemrograman Web", 0, "08:00", "09:40", "Ruang A2.1"),
        ScheduleEntry(12, "Basis Data", 2, "10:00", "11:40", "Online"),
        ScheduleEntry(11, "Pemrograman Web", 3, "13:00", "", ""),
    ])
    s.replace_assignments([
        Assignment("assign:5", 11, "Pemrograman Web", "Tugas 1 API", NOW_TS + 30 * 3600),
        Assignment("assign:6", 12, "Basis Data", "Laporan ERD", NOW_TS + 5 * 86400),
        Assignment("assign:1", 12, "Basis Data", "Lama", NOW_TS - 10),
    ])
    s.set_state("last_ok_ts", str(NOW_TS))
    s.set_state("last_sync_ts", str(NOW_TS))
    s.set_state("last_status", "ok")
    return s


def call(handler, text, sync=None):
    msg = Msg(text)
    data = {"clock": FakeClock(NOW.astimezone(timezone.utc))}
    if sync is not None:
        data["lms_sync"] = sync
    ctx = NS(application=NS(bot_data=data))
    run(handler(NS(effective_message=msg), ctx))
    return msg.sent


# --- /jadwal ----------------------------------------------------------------


def test_jadwal_today_tomorrow_week_and_day_name():
    sync = FakeSync(seeded())
    today = call(commands.jadwal_command, "/jadwal", sync)[0]
    assert "hari ini (Senin)" in today and "08:00-09:40 Pemrograman Web (Ruang A2.1)" in today
    assert "Tidak ada jadwal" in call(commands.jadwal_command, "/jadwal besok", sync)[0]
    assert "Basis Data" in call(commands.jadwal_command, "/jadwal rabu", sync)[0]
    assert "13:00 Pemrograman Web" in call(commands.jadwal_command, "/jadwal hari kamis", sync)[0]
    week = call(commands.jadwal_command, "/jadwal minggu", sync)[0]
    assert week.index("Senin:") < week.index("Rabu:") < week.index("Kamis:")
    assert call(commands.jadwal_command, "/jadwal@mybot hari ini", sync)[0] == today
    assert call(commands.jadwal_command, "/jadwal ngawur", sync) == [texts.JADWAL_USAGE]


def test_jadwal_empty_schedule_explains():
    sync = FakeSync(LmsStore(":memory:"))
    # Deliberate change (telegram-ui-overhaul 6.3): friendly empty state with a Sync button.
    assert call(commands.jadwal_command, "/jadwal", sync) == [copy.LMS_JADWAL_EMPTY]


def test_commands_when_lms_disabled():
    for handler, text in [
        (commands.jadwal_command, "/jadwal"), (commands.tugas_command, "/tugas"),
        (commands.materi_command, "/materi"), (commands.lms_command, "/lms"),
    ]:
        assert call(handler, text) == [texts.LMS_DISABLED]


# --- /tugas -----------------------------------------------------------------


def test_tugas_lists_pending_sorted_with_time_left():
    out = call(commands.tugas_command, "/tugas", FakeSync(seeded()))[0]
    assert "(2)" in out and "Lama" not in out
    assert out.index("Tugas 1 API") < out.index("Laporan ERD")
    assert "30 jam lagi" in out and "5 hari lagi" in out and "WITA" in out


def test_tugas_no_data_and_empty():
    assert call(commands.tugas_command, "/tugas", FakeSync(LmsStore(":memory:"))) == [texts.LMS_NO_DATA]
    s = LmsStore(":memory:")
    s.set_state("last_ok_ts", "1")
    assert call(commands.tugas_command, "/tugas", FakeSync(s)) == [texts.TUGAS_EMPTY]


def test_tugas_truncates_long_list():
    s = seeded()
    s.replace_assignments([Assignment(f"a:{i}", 1, "M", f"T{i:02d}", NOW_TS + 3600 * (i + 1)) for i in range(20)])
    out = call(commands.tugas_command, "/tugas", FakeSync(s))[0]
    assert "(20)" in out and "… dan 5 lagi" in out and "T14" in out and "T15" not in out


# --- /materi ----------------------------------------------------------------


def test_materi_list_search_and_not_found():
    s = seeded()
    s.upsert_materials(parse_contents(Course(11, "PW", "Pemrograman Web"), fixture("contents")), 5, baseline=True)
    s.set_download("11:501:/Silabus PW.pdf", "done", "x")
    sync = FakeSync(s)
    allrows = call(commands.materi_command, "/materi", sync)[0]
    assert "Materi terbaru (4)" in allrows
    found = call(commands.materi_command, "/materi silabus pdf", sync)[0]
    assert "Silabus" in found and "Silabus PW.pdf" in found and "tersimpan" in found
    assert "Slide" not in found
    assert call(commands.materi_command, "/materi zzz", sync) == [texts.MATERI_NOT_FOUND.format(query="zzz")]
    assert call(commands.materi_command, "/materi", FakeSync(LmsStore(":memory:"))) == [texts.MATERI_EMPTY]


# --- /lms -------------------------------------------------------------------


def test_lms_status_snooze_resume_and_usage():
    s = seeded()
    sync = FakeSync(s)
    status = call(commands.lms_command, "/lms", sync)[0]
    # Deliberate change (telegram-ui-overhaul 6.1): /lms opens the hub (pending tasks only, no quiet hours line).
    assert "2 tugas pending" in status and "2 matkul" in status and "Notifikasi: aktif" in status
    out = call(commands.lms_command, "/lms jeda 3", sync)[0]
    assert "3 jam" in out and s.get_state(SNOOZE_KEY) == str(NOW_TS + 3 * 3600)
    assert "dijeda sampai" in call(commands.lms_command, "/lms", sync)[0]
    assert call(commands.lms_command, "/lms lanjut", sync) == [texts.LMS_SNOOZE_CLEARED]
    assert s.get_state(SNOOZE_KEY) is None
    call(commands.lms_command, "/lms jeda", sync)
    assert s.get_state(SNOOZE_KEY) == str(NOW_TS + 8 * 3600)
    for bad in ("/lms jeda abc", "/lms jeda 0", "/lms jeda 99999", "/lms apa"):
        assert call(commands.lms_command, bad, sync) == [texts.LMS_USAGE]


def test_lms_sync_reports_result_and_paused():
    from app.lms.sync import STATUS_OK, STATUS_PAUSED, STATUS_NETWORK_ERROR, SyncResult

    ok = FakeSync(seeded(), SyncResult(STATUS_OK, 2, 3, 4))
    out = call(commands.lms_command, "/lms sync", ok)
    assert out[0] == texts.LMS_SYNC_STARTED and "2 matkul, 3 tugas, 4 jadwal" in out[1] and ok.calls == 1
    assert call(commands.lms_command, "/lms sync", FakeSync(seeded(), SyncResult(STATUS_PAUSED)))[-1] == texts.LMS_STATUS_PAUSED
    assert "network_error" in call(commands.lms_command, "/lms sync", FakeSync(seeded(), SyncResult(STATUS_NETWORK_ERROR)))[-1]


def test_status_shows_token_pause():
    s = seeded()
    s.set_state("paused_token_fp", "abc")
    assert texts.LMS_STATUS_PAUSED in call(commands.lms_command, "/lms", FakeSync(s))[0]


# --- help and registration --------------------------------------------------


def test_help_lists_new_commands():
    for cmd in ("/jadwal", "/tugas", "/materi", "/lms"):
        assert cmd in texts.HELP_TEXT


def test_handlers_registered_before_unknown_command():
    app = NS(handlers=[], add_handler=lambda h, group=0: app.handlers.append(h), add_error_handler=lambda h: None)
    settings = Settings.from_env({"TELEGRAM_BOT_TOKEN": "tg", "TELEGRAM_ALLOWED_USER_ID": "1"})
    register_handlers(NS(add_handler=lambda h, group=0: app.handlers.append(h), add_error_handler=lambda h: None,
                         bot_data={}), settings, None)
    names = [sorted(h.commands) for h in app.handlers if isinstance(h, CommandHandler)]
    flat = [c for n in names for c in n]
    for cmd in ("jadwal", "tugas", "materi", "lms", "ask", "catat", "routine"):
        assert cmd in flat


# --- digest and /ask context ------------------------------------------------


def test_digest_content():
    out = views.build_digest(seeded(), NOW.astimezone(timezone.utc))
    assert "Senin, 9 Juni 2025" in out and "08:00-09:40 Pemrograman Web" in out
    assert "Tugas 1 API" in out and "Lama" not in out
    empty = views.build_digest(LmsStore(":memory:"), NOW.astimezone(timezone.utc))
    assert texts.LMS_DIGEST_NO_SCHEDULE in empty and texts.LMS_DIGEST_NO_TASKS in empty


def test_is_lms_question():
    for q in ("apa tugas saya?", "kapan deadline besok", "jadwal kuliah hari ini", "ada kelas apa"):
        assert views.is_lms_question(q)
    for q in ("siapa saya", "apa itu ERD", "resep nasi goreng"):
        assert not views.is_lms_question(q)


def test_ask_context_is_deterministic_and_absolute():
    s = seeded()
    a = views.build_ask_context(s, NOW.astimezone(timezone.utc))
    assert a == views.build_ask_context(s, NOW.astimezone(timezone.utc))
    assert "Senin, 9 Juni 2025 09:00 WITA" in a and "- Senin: 08:00-09:40 Pemrograman Web (Ruang A2.1)" in a
    assert "Tugas 1 API (Pemrograman Web), deadline Selasa, 10 Juni 2025 15:00 WITA" in a
    assert "Lama" not in a


def _ask(text, bot_data_extra, reader=None, router=None):
    reader = reader or FakeReader(discovered=("personal",), data={"personal": [Fact("1", "Nama saya Budi")]})
    router = router or FakeRouter()
    provider = ask.lms_context_provider(bot_data_extra)
    res = run(ask.run_ask(text, reader, router, lms_context=provider))
    return res, router


def test_ask_injects_lms_block_for_lms_question():
    data = {"lms_sync": FakeSync(seeded()), "clock": FakeClock(NOW.astimezone(timezone.utc))}
    res, router = _ask("/ask apa tugas yang harus kukumpulkan?", data)
    assert res.ok
    user = router.messages[-1]["content"]
    assert "Data LMS (resmi" in user and "Tugas 1 API" in user and "Nama saya Budi" in user
    assert "Data LMS" in router.messages[0]["content"]  # rule in the system prompt


def test_ask_no_injection_for_other_question_or_disabled():
    data = {"lms_sync": FakeSync(seeded()), "clock": FakeClock(NOW.astimezone(timezone.utc))}
    res, router = _ask("/ask siapa saya", data)
    assert "Data LMS" not in router.messages[-1]["content"]
    assert router.messages[0]["content"] == texts.ASK_SYSTEM_PROMPT
    res, router = _ask("/ask apa tugas saya", {})
    assert "Data LMS" not in router.messages[-1]["content"]


def test_ask_lms_question_answers_even_without_facts():
    data = {"lms_sync": FakeSync(seeded()), "clock": FakeClock(NOW.astimezone(timezone.utc))}
    res, router = _ask("/ask jadwal kuliah saya", data, reader=FakeReader(discovered=("personal",), data={}))
    assert res.ok and "Senin: 08:00" in router.messages[-1]["content"]
    res, router = _ask("/ask siapa saya", data, reader=FakeReader(discovered=("personal",), data={}))
    assert not res.ok  # non LMS questions keep the old no-results notice


def test_ask_context_failure_does_not_break_ask():
    class Broken:
        @property
        def store(self):
            raise RuntimeError("db gone")

    data = {"lms_sync": Broken()}
    res, router = _ask("/ask apa tugas saya", data)
    assert res.ok and "Data LMS" not in router.messages[-1]["content"]


def test_followup_messages_keep_lms_block():
    msgs = ask._build_messages("lanjut tugasnya?", [], history=[ask.Turn(1, "q", "a")], standalone="tugas apa", extra_context="Data LMS (resmi: x")
    assert "Data LMS (resmi" in msgs[0]["content"] + msgs[-1]["content"]
    assert msgs[-1]["content"].startswith("Pertanyaan lanjutan")


def test_followup_handler_injects_lms_block(tmp_path):
    from app.memory import followup
    from app.store import Store, to_local_iso, LOCAL_TZ as SWITA
    from tests.test_followup import FakeMessage, ScriptedRouter

    store = Store(str(tmp_path / "bot.db"))
    store.open_ask_session(None, "Apa tugas saya?", "Ada tugas.", [100], to_local_iso(datetime.now(SWITA)), 5)
    router = ScriptedRouter(rewrite="deadline tugas pemrograman web")
    reader = FakeReader(discovered=("personal",), data={"personal": [Fact("1", "Fakta")]})
    settings = NS(followup_max_turns=5, followup_idle_minutes=30)
    bot_data = {"store": store, "settings": settings, "router": router, "hindsight": reader,
                "lms_sync": FakeSync(seeded()), "clock": FakeClock(NOW.astimezone(timezone.utc))}
    msg = FakeMessage("kapan deadline-nya?", reply_to=100)
    run(followup.followup_handler(NS(effective_message=msg), NS(application=NS(bot_data=bot_data))))
    assert msg.sent  # follow-up still answers
    assert len(router.answer_calls) == 1
    assert "Data LMS (resmi" in router.answer_calls[0][-1]["content"]
    assert "Tugas 1 API" in router.answer_calls[0][-1]["content"]
    store.close()


def test_followup_handler_without_lms_unchanged(tmp_path):
    from app.memory import followup
    from app.store import Store, to_local_iso, LOCAL_TZ as SWITA
    from tests.test_followup import FakeMessage, ScriptedRouter

    store = Store(str(tmp_path / "bot.db"))
    store.open_ask_session(None, "Apa tugas saya?", "Ada tugas.", [100], to_local_iso(datetime.now(SWITA)), 5)
    router = ScriptedRouter(rewrite="deadline tugas")
    reader = FakeReader(discovered=("personal",), data={"personal": [Fact("1", "Fakta")]})
    bot_data = {"store": store, "settings": NS(followup_max_turns=5, followup_idle_minutes=30),
                "router": router, "hindsight": reader}
    msg = FakeMessage("kapan deadline-nya?", reply_to=100)
    run(followup.followup_handler(NS(effective_message=msg), NS(application=NS(bot_data=bot_data))))
    assert "Data LMS" not in router.answer_calls[0][-1]["content"]
    store.close()
