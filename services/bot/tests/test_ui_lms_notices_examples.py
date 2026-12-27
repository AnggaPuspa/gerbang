"""Example tests for LMS notice buttons (task 5.2): notify/sync markup and ``ln_callback``.

Validates: Requirements 5.1, 5.2, 5.3, 5.4, 5.5
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import httpx
from telegram import InlineKeyboardMarkup

from app import main as app_main
from app.lms.format import LOCAL_TZ, format_notice
from app.lms.models import Assignment, Course
from app.lms.notify import SNOOZE_KEY, notify_due, notice_markup
from app.lms.store import LmsStore
from app.ui import copy, kit, lms_hub
from tests.conftest import FakeBot, FakeClock, FakeMessage, FakeQuery, assert_keyboard_ok
from tests.lms_helpers import FakeMoodle, fixture, make_config
from tests.test_lms_notify_sync import NOW as SYNC_NOW
from tests.test_lms_notify_sync import Sink, build

NOW = datetime(2025, 6, 9, 9, 0, tzinfo=LOCAL_TZ)  # Monday 09:00 WITA
NOW_TS = int(NOW.timestamp())
DEADLINE = NOW_TS + 30 * 3600


def run(coro):
    return asyncio.run(coro)


def A(i="assign:5", deadline=DEADLINE, name="Tugas 1 API"):
    return Assignment(i, 11, "Pemrograman Web", name, deadline)


def notify(store, items, sink, now_ts, stages=(72, 24)):
    return run(
        notify_due(
            store, items, sink, now_ts=now_ts, stages=stages,
            quiet_start="22:00", quiet_end="06:00", baseline=False,
        )
    )


def flat(markup: InlineKeyboardMarkup):
    return [b for row in markup.inline_keyboard for b in row]


def check_notice_markup(markup) -> None:
    assert isinstance(markup, InlineKeyboardMarkup)
    assert_keyboard_ok(markup)
    buttons = flat(markup)
    assert [b.text for b in buttons] == [copy.LMS_NOTICE_BTN_TUGAS, copy.LMS_NOTICE_BTN_SNOOZE]
    assert [b.callback_data for b in buttons] == ["ln:t", "ln:z3"]
    assert getattr(buttons[0], "style", None) == kit.PRIMARY
    assert getattr(buttons[1], "style", None) is None


# --- markup on notices, none on alerts ------------------------------------------


def test_labels_are_the_spec_labels():
    assert copy.LMS_NOTICE_BTN_TUGAS == "📝 Lihat Tugas"
    assert copy.LMS_NOTICE_BTN_SNOOZE == "🔕 Jeda 3 Jam"
    check_notice_markup(notice_markup())


def test_new_notice_and_staged_reminder_carry_buttons():
    store, sink = LmsStore(":memory:"), Sink()
    a = A()
    assert notify(store, [a], sink, NOW_TS) == 1
    assert "Tugas baru" in sink.messages[0]
    assert notify(store, [a], sink, DEADLINE - 23 * 3600) == 1
    assert "24 jam" in sink.messages[1]
    assert len(sink.markups) == 2
    for markup in sink.markups:
        check_notice_markup(markup)


def test_notice_text_is_plain_format_notice_output():
    store, sink = LmsStore(":memory:"), Sink()
    a = A(name="Laporan <A> & B")
    notify(store, [a], sink, NOW_TS)
    assert sink.messages[0] == format_notice("new", [a])
    assert "<A> & B" in sink.messages[0]  # plain text, sent without parse_mode


def test_failed_notice_send_still_releases_claim():
    store, sink = LmsStore(":memory:"), Sink()
    a = A()
    sink.fail = True
    assert notify(store, [a], sink, NOW_TS) == 0
    assert not store.is_claimed(a.id, "new", DEADLINE)


def test_token_alert_has_no_buttons():
    moodle = FakeMoodle({"core_webservice_get_site_info": fixture("invalidtoken")})
    sink = Sink()
    sync, _ = build(moodle, sink, SYNC_NOW)
    run(sync.run_once())
    assert len(sink.messages) == 1 and sink.markups == [None]


def test_keepalive_alerts_have_no_buttons():
    moodle, sink = FakeMoodle(), Sink()
    sync, _ = build(moodle, sink, SYNC_NOW)
    moodle.fail = lambda fn: httpx.ConnectTimeout("t")
    for _ in range(3):
        run(sync.keepalive())
    assert len(sink.messages) == 1 and sink.markups == [None]
    moodle2 = FakeMoodle({"core_webservice_get_site_info": fixture("invalidtoken")})
    sink2 = Sink()
    sync2, _ = build(moodle2, sink2, SYNC_NOW)
    run(sync2.keepalive())
    assert len(sink2.messages) == 1 and sink2.markups == [None]


def test_sync_new_assignment_notice_has_buttons():
    moodle, sink = FakeMoodle(), Sink()
    sync, _ = build(moodle, sink, SYNC_NOW)
    run(sync.run_once())  # baseline
    events = fixture("action_events")
    events["events"].append(
        {"id": 905, "name": "Tugas Baru is due", "eventtype": "due", "modulename": "assign",
         "instance": 7, "timesort": 1750300000, "course": {"id": 11, "fullname": "Pemrograman Web"}}
    )
    moodle.responses["core_calendar_get_action_events_by_timesort"] = events
    assert run(sync.run_once()).sent == 1
    check_notice_markup(sink.markups[0])


def test_main_send_passes_markup_and_parse_mode_only_when_given():
    bot = FakeBot()
    app = NS(bot=bot, bot_data={})
    settings = NS(lms=make_config(), allowed_user_id=77)
    app_main._setup_lms(app, settings, FakeClock(NOW.astimezone(timezone.utc)))
    send = app.bot_data["lms_sync"]._send
    markup = notice_markup()
    run(send("notice", markup))
    run(send("alert"))
    run(send("html", None, parse_mode="HTML"))
    (_, first), (_, second), (_, third) = bot.calls
    assert first == {"chat_id": 77, "text": "notice", "reply_markup": markup}
    assert second == {"chat_id": 77, "text": "alert"}
    assert third == {"chat_id": 77, "text": "html", "parse_mode": "HTML"}
    run(app.bot_data["lms_sync"].aclose())


# --- ln_callback --------------------------------------------------------------------


class FakeSync:
    def __init__(self, store):
        self.store = store
        self.config = NS(quiet_start="22:00", quiet_end="06:00")


def seeded() -> LmsStore:
    s = LmsStore(":memory:")
    s.replace_courses([Course(11, "PW", "Pemrograman Web")])
    s.replace_assignments([A(), A("assign:6", NOW_TS + 5 * 86400, "Laporan ERD")])
    s.set_state("last_ok_ts", str(NOW_TS))
    return s


def tap(data, store=None, text="🆕 Tugas baru di LMS:\n• A <b> & c", with_sync=True):
    bot_data = {"clock": FakeClock(NOW.astimezone(timezone.utc))}
    if with_sync:
        bot_data["lms_sync"] = FakeSync(store if store is not None else seeded())
    message = FakeMessage(text, message_id=9, chat_id=42)
    query = FakeQuery(data, message)
    context = NS(bot_data=bot_data, bot=FakeBot(), application=NS(bot_data=bot_data))
    run(lms_hub.ln_callback(NS(callback_query=query), context))
    return query, message


def test_ln_pattern_matches_only_ln():
    assert re.match(lms_hub.LN_PATTERN, "ln:t") and re.match(lms_hub.LN_PATTERN, "ln:z3")
    assert not re.match(lms_hub.LN_PATTERN, "nv:lm")
    assert not re.match(lms_hub.LN_PATTERN, "xln:t")


def test_ln_t_edits_notice_into_tugas_screen_with_back():
    query, message = tap("ln:t")
    assert query.answers == [(None, {})]
    assert len(message.edits) == 1
    edit = message.edits[0]
    assert "Tugas 1 API" in edit["text"] and "Laporan ERD" in edit["text"]
    assert edit["parse_mode"] == "HTML"
    markup = edit["reply_markup"]
    assert_keyboard_ok(markup)
    assert [(b.text, b.callback_data) for b in flat(markup)] == [
        (copy.BACK, "nv:lm"),
        (copy.MENU, "nv:h"),
    ]


def test_ln_z3_snoozes_three_hours_and_removes_keyboard():
    store = seeded()
    query, message = tap("ln:z3", store)
    assert store.get_state(SNOOZE_KEY) == str(NOW_TS + 3 * 3600)
    assert query.answers == [(copy.LMS_NOTICE_SNOOZE_TOAST, {})]
    edit = message.edits[0]
    assert "reply_markup" not in edit
    assert edit["parse_mode"] == "HTML"
    assert edit["text"].startswith("🆕 Tugas baru di LMS:\n• A &lt;b&gt; &amp; c\n")
    assert edit["text"].endswith("<i>🔕 Jeda sampai 12:00 WITA</i>")


def test_ln_z3_then_notices_are_deferred_until_resume():
    store = seeded()
    tap("ln:z3", store)
    sink = Sink()
    a = A()
    assert notify(store, [a], sink, NOW_TS + 3600) == 0
    assert sink.messages == []
    assert notify(store, [a], sink, NOW_TS + 3 * 3600 + 60) == 1


def test_ln_z3_with_empty_message_text_still_shows_resume_line():
    query, message = tap("ln:z3", text=None)
    assert message.edits[0]["text"] == "<i>🔕 Jeda sampai 12:00 WITA</i>"


def test_ln_unknown_or_stale_data_gives_toast_and_changes_nothing():
    store = seeded()
    for data in ("ln:x", "ln:", "ln:z4", "ln:t:1", ""):
        query, message = tap(data, store)
        assert query.answers == [(copy.STALE_BUTTON, {})]
        assert message.edits == []
    assert store.get_state(SNOOZE_KEY) is None


def test_ln_with_lms_disabled_gives_toast_and_changes_nothing():
    for data in ("ln:t", "ln:z3"):
        query, message = tap(data, with_sync=False)
        assert query.answers == [(copy.LMS_NOTICE_DISABLED, {})]
        assert message.edits == []


def test_ln_answers_once_even_when_edit_fails():
    class BrokenMessage(FakeMessage):
        async def edit_text(self, text, **kw):
            raise RuntimeError("boom")

    bot_data = {"clock": FakeClock(NOW.astimezone(timezone.utc)), "lms_sync": FakeSync(seeded())}
    query = FakeQuery("ln:t", BrokenMessage("x", message_id=9, chat_id=42))
    context = NS(bot_data=bot_data, bot=FakeBot())
    run(lms_hub.ln_callback(NS(callback_query=query), context))
    assert query.answers == [(None, {})]


def test_ln_without_callback_query_is_ignored():
    run(lms_hub.ln_callback(NS(callback_query=None), NS(bot_data={})))
