"""Property tests for the LMS hub and notices (task 5.3).

Requirements 5.3 (snooze 3 h from a notice) and 6.4 (second sync tap while running) are
covered by the example tests in tests/test_ui_lms_notices_examples.py
(test_ln_z3_snoozes_three_hours_and_removes_keyboard) and tests/test_ui_lms_examples.py
(test_sync_second_tap_while_running_does_not_start_another), so they are not repeated here.
"""
from __future__ import annotations

import asyncio
import os
import re
import string
import tempfile
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import httpx
from hypothesis import given, settings
from hypothesis import strategies as st
from telegram import InlineKeyboardMarkup

from app import texts
from app.lms.format import LOCAL_TZ
from app.lms.models import Assignment, Course, Material, ScheduleEntry
from app.lms.notify import SNOOZE_KEY, notify_due
from app.lms.store import LmsStore
from app.ui import copy, kit, lms_hub, nav
from tests.conftest import FakeBot, FakeClock, FakeMessage, assert_keyboard_ok
from tests.lms_helpers import FakeMoodle, fixture
from tests.test_lms_notify_sync import NOW as SYNC_NOW
from tests.test_lms_notify_sync import Sink, build

NOW = datetime(2025, 6, 9, 9, 0, tzinfo=LOCAL_TZ)  # Monday 09:00 WITA
NOW_TS = int(NOW.timestamp())
H = 3600

# Letters, digits, space and the characters that matter for HTML escaping.
ALPHABET = string.ascii_letters + string.digits + " <>&\"'/"
text_st = st.text(alphabet=ALPHABET, min_size=1, max_size=30)
HTML_TAG = re.compile(r"</?(?:b|i|code|blockquote)(?: expandable)?>")
BARE_AMP = re.compile(r"&(?!(?:amp|lt|gt|quot);)")


def run(coro):
    return asyncio.run(coro)


def flat(markup: InlineKeyboardMarkup):
    return [b for row in markup.inline_keyboard for b in row]


# --- Property 9 -------------------------------------------------------------------


def check_notice_markup(markup) -> None:
    assert isinstance(markup, InlineKeyboardMarkup)
    assert_keyboard_ok(markup)
    buttons = flat(markup)
    assert len(markup.inline_keyboard) == 1
    assert [b.text for b in buttons] == ["📝 Lihat Tugas", "🔕 Jeda 3 Jam"]
    assert [b.callback_data for b in buttons] == ["ln:t", "ln:z3"]


assignment_st = st.tuples(
    st.integers(min_value=1, max_value=10_000),  # id
    text_st,  # name
    text_st,  # course
    st.integers(min_value=1, max_value=120),  # hours left at the first pass
)


@settings(max_examples=100, deadline=None)
@given(
    items=st.lists(assignment_st, min_size=1, max_size=8, unique_by=lambda t: t[0]),
    stages=st.lists(st.sampled_from([6, 12, 24, 48, 72]), min_size=1, max_size=4, unique=True),
    start_hour=st.integers(min_value=7, max_value=20),
    steps=st.lists(st.integers(min_value=1, max_value=30), min_size=1, max_size=4),
)
def test_property_9_notices_carry_the_buttons(items, stages, start_hour, steps):
    # Feature: telegram-ui-overhaul, Property 9: Notices carry the buttons, alerts do not
    # **Validates: Requirements 5.1, 5.4**
    start = datetime(2025, 6, 9, start_hour, 0, tzinfo=LOCAL_TZ)
    now_ts = int(start.timestamp())
    assignments = [
        Assignment(f"assign:{i}", 1, course, name, now_ts + hours_left * H)
        for i, name, course, hours_left in items
    ]
    with tempfile.TemporaryDirectory() as tmp:
        store = LmsStore(os.path.join(tmp, "lms.db"))
        try:
            sink = Sink()
            sent = 0
            ts = now_ts
            first = True
            for step in [0, *steps]:
                ts += step * H
                got = run(
                    notify_due(
                        store, assignments, sink, now_ts=ts, stages=stages,
                        quiet_start="00:00", quiet_end="00:00", baseline=False,
                    )
                )
                if first:
                    assert got >= 1  # every assignment is new on the first pass
                    first = False
                sent += got
            assert sent == len(sink.messages) == len(sink.markups) >= 1
            for markup in sink.markups:
                check_notice_markup(markup)
            assert all(isinstance(m, str) and m for m in sink.messages)
        finally:
            store.close()


@settings(max_examples=100, deadline=None)
@given(
    kind=st.sampled_from(["keepalive_timeout", "keepalive_token", "sync_token"]),
    failures=st.integers(min_value=3, max_value=6),
)
def test_property_9_alerts_carry_no_markup(kind, failures):
    # Feature: telegram-ui-overhaul, Property 9: Notices carry the buttons, alerts do not
    # **Validates: Requirements 5.1, 5.4**
    with tempfile.TemporaryDirectory() as tmp:
        store = LmsStore(os.path.join(tmp, "lms.db"))
        sync = None
        try:
            sink = Sink()
            if kind == "keepalive_timeout":
                moodle = FakeMoodle()
                sync, _ = build(moodle, sink, SYNC_NOW, store=store)
                moodle.fail = lambda fn: httpx.ConnectTimeout("t")
                for _ in range(failures):
                    run(sync.keepalive())
            else:
                moodle = FakeMoodle({"core_webservice_get_site_info": fixture("invalidtoken")})
                sync, _ = build(moodle, sink, SYNC_NOW, store=store)
                run(sync.keepalive() if kind == "keepalive_token" else sync.run_once())
            assert len(sink.messages) >= 1  # the alert was actually sent
            assert sink.markups == [None] * len(sink.messages)
        finally:
            if sync is not None:
                run(sync.aclose())
            store.close()


# --- Property 10 ------------------------------------------------------------------


course_st = st.lists(
    st.tuples(st.integers(min_value=1, max_value=50), text_st), max_size=4, unique_by=lambda t: t[0]
)
assignment_rows_st = st.lists(
    st.tuples(text_st, st.integers(min_value=-48, max_value=240)), max_size=25
)
schedule_st = st.lists(
    st.tuples(
        text_st,
        st.integers(min_value=0, max_value=6),
        st.sampled_from(["08:00", "10:00", "13:30"]),
        st.sampled_from(["", "09:40", "15:10"]),
        st.one_of(st.just(""), text_st),
    ),
    max_size=10,
)
material_st = st.lists(
    st.tuples(text_st, text_st, st.one_of(st.just(""), text_st), st.booleans()), max_size=20
)
snooze_st = st.one_of(st.none(), st.integers(min_value=-5, max_value=30))  # hours from now
status_st = st.sampled_from(["ok", "token_error", "api_error", "network_error"])


def populate(store: LmsStore, courses, tasks, schedule, materials, has_sync, snooze, status):
    store.replace_courses([Course(i, "C", name) for i, name in courses])
    store.replace_assignments(
        [Assignment(f"assign:{n}", 1, "Matkul", name, NOW_TS + hrs * H) for n, (name, hrs) in enumerate(tasks)]
    )
    store.replace_schedule([ScheduleEntry(1, name, day, start, end, room) for name, day, start, end, room in schedule])
    store.upsert_materials(
        [
            Material(f"1:{n}:/{n}", 1, course, "S", module, "resource", file_name=file)
            for n, (module, course, file, _) in enumerate(materials)
        ],
        NOW_TS,
        baseline=True,
    )
    for n, (_, _, _, saved) in enumerate(materials):
        if saved:
            store.set_download(f"1:{n}:/{n}", "done", "x")
    if has_sync:
        store.set_state("last_ok_ts", str(NOW_TS))
        store.set_state("last_sync_ts", str(NOW_TS))
        store.set_state("last_status", status)
    if snooze is not None:
        store.set_state(SNOOZE_KEY, str(NOW_TS + snooze * H))


def ctx_for(sync) -> nav.UiContext:
    data = {"clock": FakeClock(NOW.astimezone(timezone.utc)), "lms_sync": sync}
    return nav.UiContext(
        bot_data=data, bot=FakeBot(), now=NOW.astimezone(timezone.utc), chat_id=42, message=FakeMessage()
    )


def assert_html_safe(text: str) -> None:
    """No raw ``<`` or ``>`` outside b/i/code/blockquote tags; every ``&`` is an entity."""
    stripped = HTML_TAG.sub("", text)
    assert "<" not in stripped and ">" not in stripped, f"raw angle bracket in {text!r}"
    assert not BARE_AMP.search(stripped), f"bare ampersand in {text!r}"
    for tag in ("b", "i", "code", "blockquote"):
        assert len(re.findall(rf"<{tag}[ >]", text)) == text.count(f"</{tag}>"), f"unbalanced <{tag}> in {text!r}"


def labels(scr: nav.Screen) -> list[str]:
    return [b.text for row in scr.rows for b in row]


def check_screen(scr: nav.Screen) -> None:
    assert scr.text.strip()
    assert any(scr.rows)
    assert_keyboard_ok(kit.markup(scr.rows))
    assert_html_safe(scr.text)


def check_deep(scr: nav.Screen) -> None:
    """Screens below the hub carry both « Kembali and 🏠 Menu."""
    assert copy.BACK in labels(scr) and copy.MENU in labels(scr)


def sync_buttons(scr: nav.Screen) -> list:
    return [b for row in scr.rows for b in row if b.text.startswith("🔄 Sync")]


@settings(max_examples=100, deadline=None)
@given(
    courses=course_st,
    tasks=assignment_rows_st,
    schedule=schedule_st,
    materials=material_st,
    has_sync=st.booleans(),
    snooze=snooze_st,
    status=status_st,
)
def test_property_10_no_hub_screen_is_empty(courses, tasks, schedule, materials, has_sync, snooze, status):
    # Feature: telegram-ui-overhaul, Property 10: No hub screen is empty
    # **Validates: Requirements 6.3**
    with tempfile.TemporaryDirectory() as tmp:
        store = LmsStore(os.path.join(tmp, "lms.db"))
        try:
            populate(store, courses, tasks, schedule, materials, has_sync, snooze, status)
            ctx = ctx_for(NS(store=store))

            hub = lms_hub.hub_screen(ctx)
            tugas = lms_hub.tugas_screen(ctx)
            jadwal = {arg: lms_hub.jadwal_screen(ctx, arg) for arg in ("hari ini", "besok", "minggu")}
            materi = lms_hub.materi_screen(ctx)
            snooze_menu = lms_hub.snooze_menu_screen()

            for scr in (hub, tugas, materi, snooze_menu, *jadwal.values()):
                check_screen(scr)
            for scr in (tugas, materi, snooze_menu, *jadwal.values()):
                check_deep(scr)
            assert copy.BACK in labels(hub)

            # empty-state texts with a 🔄 Sync button
            if not has_sync and not courses:
                assert texts.LMS_NO_DATA in hub.text
                assert sync_buttons(hub)
            if not has_sync:
                assert tugas.text == texts.LMS_NO_DATA
                assert [b.callback_data for b in sync_buttons(tugas)] == ["nv:lm:sy"]
            if not schedule:
                for scr in jadwal.values():
                    assert scr.text == copy.LMS_JADWAL_EMPTY
                    assert [b.callback_data for b in sync_buttons(scr)] == ["nv:lm:sy"]
            else:
                for scr in jadwal.values():
                    assert not sync_buttons(scr)
            if not materials:
                assert texts.MATERI_EMPTY in materi.text
                assert [b.callback_data for b in sync_buttons(materi)] == ["nv:lm:sy"]
            else:
                assert not sync_buttons(materi)
        finally:
            store.close()


@settings(max_examples=100, deadline=None)
@given(query=st.text(alphabet=ALPHABET, max_size=30), materials=material_st)
def test_property_10_materi_search_screen_is_never_empty(query, materials):
    # Feature: telegram-ui-overhaul, Property 10: No hub screen is empty
    # **Validates: Requirements 6.3**
    with tempfile.TemporaryDirectory() as tmp:
        store = LmsStore(os.path.join(tmp, "lms.db"))
        try:
            populate(store, [], [], [], materials, False, None, "ok")
            scr = lms_hub.materi_search_screen(ctx_for(NS(store=store)), query)
            check_screen(scr)
            check_deep(scr)
        finally:
            store.close()
