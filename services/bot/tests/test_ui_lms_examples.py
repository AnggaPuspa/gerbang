"""Example tests for app/ui/lms_hub.py (task 5.1).

Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 13.1
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest
from telegram import ForceReply

from app import texts
from app.lms import commands
from app.lms.format import LOCAL_TZ
from app.lms.models import Assignment, Course, ScheduleEntry
from app.lms.notify import SNOOZE_KEY
from app.lms.parse import parse_contents
from app.lms.store import LmsStore
from app.lms.sync import STATUS_NETWORK_ERROR, STATUS_OK, STATUS_PAUSED, SyncResult
from app.store import Store
from app.ui import copy, kit, lms_hub, nav, prompts
from tests.conftest import FakeBot, FakeClock, FakeMessage, FakeQuery, assert_keyboard_ok
from tests.lms_helpers import fixture

NOW = datetime(2025, 6, 9, 9, 0, tzinfo=LOCAL_TZ)  # Monday 09:00 WITA
NOW_TS = int(NOW.timestamp())


def run(coro):
    return asyncio.run(coro)


class FakeSync:
    def __init__(self, store, result=None, gate: asyncio.Event | None = None):
        self.store = store
        self.config = NS(quiet_start="22:00", quiet_end="06:00", materi_download_enabled=False, keepalive_enabled=True)
        self.result = result or SyncResult(STATUS_OK, 1, 2, 3)
        self.gate = gate
        self.calls = 0

    async def run_once(self):
        self.calls += 1
        if self.gate is not None:
            await self.gate.wait()
        return self.result


def seeded() -> LmsStore:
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


def bot_data(sync=None, **extra):
    data = {"clock": FakeClock(NOW.astimezone(timezone.utc))}
    if sync is not None:
        data["lms_sync"] = sync
    data.update(extra)
    return data


def ctx_for(data) -> nav.UiContext:
    return nav.UiContext(bot_data=data, bot=FakeBot(), now=NOW.astimezone(timezone.utc), chat_id=42, message=FakeMessage())


def build(data, *args: str) -> nav.Screen:
    return run(nav.SCREENS["lm"](ctx_for(data), tuple(args)))


def flat(scr: nav.Screen):
    return [b for row in scr.rows for b in row]


def labels(scr: nav.Screen) -> list[str]:
    return [b.text for b in flat(scr)]


def button(scr: nav.Screen, text: str):
    return next(b for b in flat(scr) if b.text == text)


def callbacks(scr: nav.Screen) -> list[str]:
    return [b.callback_data for b in flat(scr)]


def tap(data, callback: str, message: FakeMessage | None = None):
    query = FakeQuery(callback, message or FakeMessage(message_id=9, chat_id=42))
    context = NS(bot_data=data, bot=FakeBot(), application=NS(bot_data=data))
    run(nav.nv_callback(NS(callback_query=query), context))
    return query


def check_screen(scr: nav.Screen) -> None:
    assert scr.text
    assert flat(scr)
    assert_keyboard_ok(kit.markup(scr.rows))


# --- hub ----------------------------------------------------------------------


def test_hub_text_and_buttons():
    scr = build(bot_data(FakeSync(seeded())))
    check_screen(scr)
    assert scr.parse_mode == "HTML"
    assert scr.text.startswith("<b>🎓 Kuliah / LMS</b>")
    assert "Sync terakhir: 9 Jun 09:00 WITA · ok" in scr.text
    assert "📝 2 tugas pending · 📚 2 matkul · 🗂 4 materi" in scr.text
    assert "<i>Notifikasi: aktif</i>" in scr.text
    assert [[b.text for b in row] for row in scr.rows] == [
        ["📝 Tugas", "📅 Jadwal", "📚 Materi"],
        ["🔄 Sync Sekarang", "🔕 Jeda Notif"],
        ["« Kembali"],
    ]
    assert button(scr, "🔄 Sync Sekarang").style == kit.PRIMARY
    assert button(scr, "« Kembali").callback_data == "nv:h"
    assert callbacks(scr)[:5] == ["nv:lm:t", "nv:lm:j", "nv:lm:m", "nv:lm:sy", "nv:lm:z"]


def test_hub_shows_snooze_and_resume_button():
    s = seeded()
    s.set_state(SNOOZE_KEY, str(NOW_TS + 3 * 3600))
    scr = build(bot_data(FakeSync(s)))
    check_screen(scr)
    assert "<i>Notifikasi: dijeda sampai 12:00 WITA</i>" in scr.text
    assert "🔕 Jeda Notif" not in labels(scr)
    resume = button(scr, "🔔 Lanjutkan")
    assert resume.style == kit.SUCCESS and resume.callback_data == "nv:lm:zc"


def test_hub_expired_snooze_counts_as_active_notifications():
    s = seeded()
    s.set_state(SNOOZE_KEY, str(NOW_TS - 5))
    scr = build(bot_data(FakeSync(s)))
    assert "Notifikasi: aktif" in scr.text and "🔕 Jeda Notif" in labels(scr)


def test_hub_with_empty_store_shows_no_data_and_sync():
    scr = build(bot_data(FakeSync(LmsStore(":memory:"))))
    check_screen(scr)
    assert texts.LMS_NO_DATA in scr.text and "belum pernah" in scr.text
    assert "🔄 Sync Sekarang" in labels(scr)


def test_hub_shows_friendly_token_pause():
    s = seeded()
    s.set_state("last_status", "token_error")
    s.set_state("paused_token_fp", "abc")
    scr = build(bot_data(FakeSync(s)))
    assert "token ditolak" in scr.text and texts.LMS_STATUS_PAUSED in scr.text


def test_lms_disabled_screen_has_only_menu():
    for args in ((), ("t",), ("j", "0"), ("m",), ("sy",), ("z",)):
        scr = build(bot_data(), *args)
        assert texts.LMS_DISABLED in scr.text
        assert callbacks(scr) == ["nv:h"]


# --- tugas ----------------------------------------------------------------------


def test_tugas_tab_content_and_navigation():
    scr = build(bot_data(FakeSync(seeded())), "t")
    check_screen(scr)
    assert scr.text.startswith("<b>📝 Tugas belum dikumpulkan (2):</b>")
    assert "Tugas 1 API" in scr.text and "Lama" not in scr.text and "<blockquote" not in scr.text
    assert callbacks(scr) == ["nv:lm", "nv:h"]  # « Kembali and 🏠 Menu


def test_tugas_html_escapes_user_text():
    s = seeded()
    s.replace_assignments([Assignment("a:1", 1, "M <i>", "Tugas <b>x</b> & y", NOW_TS + 3600)])
    scr = build(bot_data(FakeSync(s)), "t")
    assert "Tugas &lt;b&gt;x&lt;/b&gt; &amp; y" in scr.text and "M &lt;i&gt;" in scr.text
    assert "<b>x</b>" not in scr.text


def test_tugas_long_list_uses_expandable_quote():
    s = seeded()
    s.replace_assignments([Assignment(f"a:{i}", 1, "M", f"T{i:02d}", NOW_TS + 3600 * (i + 1)) for i in range(20)])
    scr = build(bot_data(FakeSync(s)), "t")
    assert scr.text.startswith("<b>📝 Tugas belum dikumpulkan (20):</b>\n<blockquote expandable>")
    assert scr.text.endswith("</blockquote>") and "… dan 5 lagi" in scr.text
    assert len(scr.text) < 4096


def test_tugas_none_pending_is_friendly():
    s = seeded()
    s.replace_assignments([])
    scr = build(bot_data(FakeSync(s)), "t")
    check_screen(scr)
    assert texts.TUGAS_EMPTY in scr.text


def test_tugas_no_data_has_sync_button():
    scr = build(bot_data(FakeSync(LmsStore(":memory:"))), "t")
    check_screen(scr)
    assert scr.text == texts.LMS_NO_DATA
    assert "nv:lm:sy" in callbacks(scr) and "nv:h" in callbacks(scr)


# --- jadwal ---------------------------------------------------------------------


def test_jadwal_today_tomorrow_week_with_filter_row():
    data = bot_data(FakeSync(seeded()))
    today = build(data, "j", "0")
    check_screen(today)
    assert "hari ini (Senin)" in today.text and "08:00-09:40 Pemrograman Web (Ruang A2.1)" in today.text
    assert [b.text for b in today.rows[0]] == ["Hari ini", "Besok", "Minggu"]
    assert [b.callback_data for b in today.rows[0]] == ["nv:lm:j:0", "nv:lm:j:1", "nv:lm:j:2"]
    assert callbacks(today)[-2:] == ["nv:lm", "nv:h"]
    assert "Tidak ada jadwal" in build(data, "j", "1").text
    week = build(data, "j", "2")
    assert week.text.index("Senin:") < week.text.index("Rabu:")
    assert build(data, "j").text == today.text  # no arg means today
    assert build(data, "j", "9").text == today.text  # unknown arg means today


def test_jadwal_empty_schedule_state():
    s = seeded()
    s.replace_schedule([])
    scr = build(bot_data(FakeSync(s)), "j", "0")
    check_screen(scr)
    assert scr.text == "Belum ada jadwal. Coba sync dulu."
    assert "🔄 Sync" in labels(scr) and button(scr, "🔄 Sync").callback_data == "nv:lm:sy"


# --- materi ---------------------------------------------------------------------


def test_materi_tab_and_empty_state():
    scr = build(bot_data(FakeSync(seeded())), "m")
    check_screen(scr)
    assert scr.text.startswith("<b>📚 Materi terbaru (4):</b>")
    assert button(scr, "🔎 Cari").callback_data == "nv:lm:ms"
    assert callbacks(scr)[-2:] == ["nv:lm", "nv:h"]
    empty = build(bot_data(FakeSync(LmsStore(":memory:"))), "m")
    check_screen(empty)
    assert texts.MATERI_EMPTY in empty.text and "🔄 Sync" in labels(empty)


def test_materi_search_prompt_and_reply(tmp_path):
    store = Store(str(tmp_path / "bot.db"))
    try:
        s = seeded()
        s.set_download("11:501:/Silabus PW.pdf", "done", "x")
        data = bot_data(FakeSync(s), store=store)
        context = NS(bot_data=data, bot=FakeBot(), application=NS(bot_data=data))
        query = FakeQuery("nv:lm:ms", FakeMessage(message_id=9, chat_id=42))
        run(nav.nv_callback(NS(callback_query=query), context))
        # the prompt is a ForceReply message and is remembered with kind lms_search
        name, kw = context.bot.calls[0]
        assert name == "send_message" and kw["chat_id"] == 42
        assert isinstance(kw["reply_markup"], ForceReply)
        prompt_id = context.bot.sent[0].message_id
        found = prompts.get_prompt(store, prompt_id, NOW.astimezone(timezone.utc))
        assert found is not None and found[0].kind == "lms_search" and found[1] is False
        assert query.answers == [(None, {})]
        # the reply to the prompt is answered with the search result as a new message
        reply = FakeMessage("silabus pdf", message_id=77, chat_id=42, reply_to=prompt_id)
        run(prompts.ui_input_handler(NS(effective_message=reply), NS(bot_data=data, application=NS(bot_data=data))))
        assert len(reply.replies) == 1
        out = reply.replies[0]
        assert "Silabus PW.pdf" in out.text and "tersimpan" in out.text and "Slide" not in out.text
        assert out.parse_mode == "HTML"
        assert_keyboard_ok(out.reply_markup)
        assert prompts.get_prompt(store, prompt_id, NOW.astimezone(timezone.utc)) is None
    finally:
        store.close()


def test_materi_search_not_found_and_escaped():
    data = bot_data(FakeSync(seeded()))
    scr = lms_hub.materi_search_screen(ctx_for(data), "zz<b>")
    assert "zz&lt;b&gt;" in scr.text and "<b>zz" not in scr.text
    assert callbacks(scr) == ["nv:lm:m", "nv:h"]


# --- sync -----------------------------------------------------------------------


def test_sync_runs_once_and_rerenders_hub_with_result():
    sync = FakeSync(seeded(), SyncResult(STATUS_OK, 2, 3, 4))
    data = bot_data(sync)
    message = FakeMessage(message_id=9, chat_id=42)
    query = tap(data, "nv:lm:sy", message)
    assert sync.calls == 1
    assert query.answers == [(None, {})]
    assert message.edits[0]["text"] == texts.LMS_SYNC_STARTED  # shown before the sync runs
    final = message.edits[-1]
    assert final["text"].startswith("<b>🎓 Kuliah / LMS</b>")
    assert "✅ Sinkronisasi selesai: 2 matkul, 3 tugas, 4 jadwal." in final["text"]
    assert "🔄 Sync Sekarang" in [b.text for row in final["reply_markup"].inline_keyboard for b in row]
    assert isinstance(data[lms_hub.LOCK_KEY], asyncio.Lock) and not data[lms_hub.LOCK_KEY].locked()


def test_sync_second_tap_while_running_does_not_start_another():
    async def scenario():
        gate = asyncio.Event()
        sync = FakeSync(seeded(), gate=gate)
        data = bot_data(sync)
        first = asyncio.create_task(_tap_async(data, "nv:lm:sy"))
        for _ in range(5):
            await asyncio.sleep(0)
        assert data[lms_hub.LOCK_KEY].locked() and sync.calls == 1
        second_msg = FakeMessage(message_id=10, chat_id=42)
        await _tap_async(data, "nv:lm:sy", second_msg)
        assert sync.calls == 1
        assert copy.LMS_SYNC_RUNNING in second_msg.edits[-1]["text"]
        gate.set()
        await first
        assert sync.calls == 1

    run(scenario())


async def _tap_async(data, callback, message=None):
    query = FakeQuery(callback, message or FakeMessage(message_id=9, chat_id=42))
    context = NS(bot_data=data, bot=FakeBot(), application=NS(bot_data=data))
    await nav.nv_callback(NS(callback_query=query), context)
    return query


def test_sync_paused_and_failed_show_friendly_lines():
    for result, expected in [
        (SyncResult(STATUS_PAUSED), texts.LMS_STATUS_PAUSED),
        (SyncResult(STATUS_NETWORK_ERROR), "gagal (jaringan bermasalah)"),
    ]:
        message = FakeMessage(message_id=9, chat_id=42)
        tap(bot_data(FakeSync(seeded(), result)), "nv:lm:sy", message)
        assert expected in message.edits[-1]["text"]


def test_sync_survives_a_running_notice_failure():
    class BrokenMessage(FakeMessage):
        async def edit_text(self, text, **kw):
            if text == texts.LMS_SYNC_STARTED:
                raise RuntimeError("edit failed")
            return await super().edit_text(text, **kw)

    sync = FakeSync(seeded())
    message = BrokenMessage(message_id=9, chat_id=42)
    tap(bot_data(sync), "nv:lm:sy", message)
    assert sync.calls == 1 and "Sinkronisasi selesai" in message.edits[-1]["text"]


# --- snooze ---------------------------------------------------------------------


def test_snooze_menu_and_apply_and_resume():
    s = seeded()
    data = bot_data(FakeSync(s))
    menu = build(data, "z")
    check_screen(menu)
    assert [b.text for b in menu.rows[0]] == ["3 jam", "8 jam", "24 jam"]
    assert callbacks(menu)[:3] == ["nv:lm:z:3", "nv:lm:z:8", "nv:lm:z:24"]
    assert callbacks(menu)[-2:] == ["nv:lm", "nv:h"]
    for hours in (3, 8, 24):
        hub = build(data, "z", str(hours))
        assert s.get_state(SNOOZE_KEY) == str(NOW_TS + hours * 3600)
        assert hub.text.startswith("<b>🎓 Kuliah / LMS</b>") and "dijeda sampai" in hub.text
        assert "🔔 Lanjutkan" in labels(hub)
    assert "10 Jun 09:00 WITA" in build(data, "z", "24").text  # a snooze past today shows the date
    back = build(data, "zc")
    assert s.get_state(SNOOZE_KEY) is None and "Notifikasi: aktif" in back.text


def test_snooze_rejects_unknown_hours():
    s = seeded()
    menu = build(bot_data(FakeSync(s)), "z", "5")
    assert s.get_state(SNOOZE_KEY) is None and "Jeda notifikasi" in menu.text


# --- commands -------------------------------------------------------------------


class Msg:
    def __init__(self, text):
        self.text = text
        self.sent = []

    async def reply_text(self, text, **kw):
        self.sent.append((text, kw))
        return NS(message_id=len(self.sent))


def call(handler, text, sync=None):
    msg = Msg(text)
    data = bot_data(sync)
    run(handler(NS(effective_message=msg), NS(application=NS(bot_data=data))))
    return msg.sent


def test_commands_open_screens_with_keyboards():
    sync = FakeSync(seeded())
    (hub, kw), = call(commands.lms_command, "/lms", sync)
    assert hub.startswith("<b>🎓 Kuliah / LMS</b>") and kw["parse_mode"] == "HTML"
    assert_keyboard_ok(kw["reply_markup"])
    (tugas, kw), = call(commands.tugas_command, "/tugas", sync)
    assert "Tugas 1 API" in tugas
    assert_keyboard_ok(kw["reply_markup"])
    (jadwal, kw), = call(commands.jadwal_command, "/jadwal besok", sync)
    assert "Tidak ada jadwal" in jadwal
    assert_keyboard_ok(kw["reply_markup"])
    (materi, kw), = call(commands.materi_command, "/materi", sync)
    assert "Materi terbaru" in materi
    assert_keyboard_ok(kw["reply_markup"])
    (found, kw), = call(commands.materi_command, "/materi silabus", sync)
    assert "Silabus" in found and "Slide" not in found
    assert_keyboard_ok(kw["reply_markup"])


def test_jadwal_bad_arg_stays_plain_usage_reply():
    (text, kw), = call(commands.jadwal_command, "/jadwal ngawur", FakeSync(seeded()))
    assert text == texts.JADWAL_USAGE and "reply_markup" not in kw


def test_commands_disabled_reply_unchanged():
    for handler, text in [
        (commands.jadwal_command, "/jadwal"), (commands.tugas_command, "/tugas"),
        (commands.materi_command, "/materi"), (commands.lms_command, "/lms"),
    ]:
        assert [t for t, _ in call(handler, text)] == [texts.LMS_DISABLED]


def test_prompt_payload_is_json_with_kind(tmp_path):
    store = Store(str(tmp_path / "bot.db"))
    try:
        data = bot_data(FakeSync(seeded()), store=store)
        tap(data, "nv:lm:ms")
        stored = store.settings_with_prefix(prompts.PROMPT_PREFIX)
        assert len(stored) == 1 and json.loads(stored[0][1])["k"] == "lms_search"
    finally:
        store.close()


@pytest.mark.parametrize("data", ["nv:lm:t", "nv:lm:j:1", "nv:lm:m", "nv:lm:z"])
def test_every_tab_answers_the_query_once_and_edits_in_place(data):
    message = FakeMessage(message_id=9, chat_id=42)
    query = tap(bot_data(FakeSync(seeded())), data, message)
    assert query.answers == [(None, {})]
    assert len(message.edits) == 1 and message.replies == []
