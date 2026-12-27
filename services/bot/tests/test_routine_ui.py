"""Property tests for routine UI rendering (mobile layout)."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from hypothesis import given, settings, strategies as st

from app.routines import ui
from app.routines.model import BankScope, Routine, RoutineDraft, ScheduleSpec

NOW = datetime(2025, 3, 10, 1, 0, tzinfo=timezone.utc)
TZS = ["Asia/Jakarta", "Asia/Makassar", "Asia/Jayapura"]

_text = st.text(min_size=0, max_size=150)
_name = st.text(min_size=1, max_size=60)


@st.composite
def st_schedule(draw):
    kind = draw(st.sampled_from(["once", "daily", "weekly"]))
    tz = draw(st.sampled_from(TZS))
    t = time(draw(st.integers(0, 23)), draw(st.integers(0, 59)))
    if kind == "once":
        d = date(2025, 3, 10) + timedelta(days=draw(st.integers(0, 400)))
        return ScheduleSpec("once", tz, t, date=d)
    if kind == "weekly":
        days = draw(st.sets(st.integers(0, 6), min_size=1))
        return ScheduleSpec("weekly", tz, t, weekdays=frozenset(days))
    return ScheduleSpec("daily", tz, t)


@st.composite
def st_scope(draw):
    k = draw(st.sampled_from(["all", "list", "none"]))
    if k == "list":
        return BankScope("list", tuple(draw(st.lists(st.text(min_size=1, max_size=60), min_size=1, max_size=6))))
    return BankScope(k)


@st.composite
def st_routine(draw, rid=1):
    status = draw(st.sampled_from(["active", "paused", "done"]))
    nxt = None
    if draw(st.booleans()):
        nxt = NOW + timedelta(minutes=draw(st.integers(-5000, 500000)))
    return Routine(
        id=rid,
        name=draw(_name),
        kind=draw(st.sampled_from(["reminder", "memory", "study", "brief"])),
        schedule=draw(st_schedule()),
        purpose=draw(_text),
        scope=draw(st_scope()),
        status=status,
        next_run_at=nxt,
    )


@st.composite
def st_routines(draw):
    n = draw(st.integers(0, 20))
    ids = draw(st.lists(st.integers(1, 10**6), min_size=n, max_size=n, unique=True))
    return [draw(st_routine(rid=i)) for i in ids]


def _check_rows(rows):
    for row in rows:
        assert 1 <= len(row) <= ui.MAX_BUTTONS_PER_ROW
        for label, data in row:
            if label == ui.SAVE_AS_NOTE_LABEL:
                assert len(row) == 1
            else:
                assert 1 <= len(label) <= ui.MAX_LABEL_CHARS
            assert len(data.encode("ascii")) <= ui.CALLBACK_MAX_BYTES


# Feature: daily-capture-routines-natural-ask, Property 34: Lists, cards and keyboards fit the mobile layout
@settings(max_examples=100, deadline=None)
@given(routines=st_routines())
def test_list_fits_mobile_layout(routines):
    """**Validates: Requirements 11.1, 13.1, 13.2, 34.5**"""
    ordered = ui.order_routines(routines)
    # Ordering: active by next occurrence, then paused, then done.
    ranks = [{"active": 0, "paused": 1, "done": 2}[r.status] for r in ordered]
    assert ranks == sorted(ranks)
    active = [r for r in ordered if r.status == "active"]
    far = datetime.max.replace(tzinfo=timezone.utc)
    keys = [r.next_run_at or far for r in active]
    assert keys == sorted(keys)

    text, rows = ui.render_list(routines, NOW)
    _check_rows(rows)
    # Last row is the lone "? Baru" button; routine buttons come before it.
    assert rows[-1] == [(ui.NEW_LABEL, "rt:new")]
    if routines:
        assert sum(len(r) for r in rows[:-1]) == len(routines)
        for button, routine in zip([b for r in rows[:-1] for b in r], ordered):
            assert button == (ui.list_button_label(routine), ui.cb_open(routine.id))
        for number, routine in enumerate(ordered, start=1):
            assert len(ui.render_list_entry(number, routine, NOW).split("\n")) <= ui.LIST_ENTRY_MAX_LINES


@settings(max_examples=100, deadline=None)
@given(routine=st_routine(), draft_id=st.from_regex(r"[0-9a-f]{8}", fullmatch=True))
def test_cards_and_keyboards_fit_mobile_layout(routine, draft_id):
    """**Validates: Requirements 11.1, 13.1, 13.2, 34.5**"""
    text, rows = ui.render_routine_card(routine, NOW)
    assert len(text.split("\n")) <= ui.CARD_MAX_LINES
    _check_rows(rows)

    draft = RoutineDraft(
        id=draft_id, name=routine.name, kind=routine.kind, schedule=routine.schedule,
        purpose=routine.purpose, scope=routine.scope,
    )
    text, rows = ui.render_draft_card(draft, NOW)
    assert len(text.split("\n")) <= ui.CARD_MAX_LINES
    _check_rows(rows)

    _, rows = ui.render_edit_menu(routine)
    _check_rows(rows)
    _, rows = ui.render_delete_confirm(routine)
    _check_rows(rows)
    _check_rows([ui.session_save_row("aq:f")])


# Feature: daily-capture-routines-natural-ask, Property 35: Callback data fits in 64 bytes
@settings(max_examples=100, deadline=None)
@given(
    rid=st.integers(min_value=1, max_value=2**63 - 1),
    draft_id=st.from_regex(r"[0-9a-f]{8}", fullmatch=True),
    field=st.sampled_from(list(ui.EDIT_FIELDS)),
    action=st.sampled_from(["s", "e", "x"]),
    session_id=st.uuids().map(lambda u: u.hex),
    message_id=st.integers(min_value=1, max_value=2**63 - 1),
)
def test_callback_data_fits_in_64_bytes(rid, draft_id, field, action, session_id, message_id):
    """**Validates: Requirements 18.2, 24.7**"""
    from app.capture.handlers import retry_markup
    from app.capture.retry import parse_retry_data
    from app.memory import session_ui

    def check(data):
        assert data.isascii()
        assert 1 <= len(data.encode("ascii")) <= 64

    for data in (
        ui.cb_list(), ui.cb_open(rid), ui.cb_pause(rid), ui.cb_activate(rid), ui.cb_run(rid),
        ui.cb_edit_menu(rid), ui.cb_delete(rid), ui.cb_delete_confirm(rid),
    ):
        check(data)
        parsed = ui.parse_callback(data)
        assert parsed is not None
        assert parsed.routine_id == rid or data == "rt:l"
    data = ui.cb_edit_field(rid, field)
    check(data)
    parsed = ui.parse_callback(data)
    assert (parsed.routine_id, parsed.field) == (rid, field)
    data = ui.cb_draft(action, draft_id)
    check(data)
    parsed = ui.parse_callback(data)
    assert (parsed.action, parsed.draft_id) == (action, draft_id)

    for data in (session_ui.cb_end(session_id), session_ui.cb_note(session_id), session_ui.CB_FAIL):
        check(data)
    assert session_ui.cb_end(session_id) == f"aq:e:{session_id[:8]}"
    assert session_ui.cb_note(session_id) == f"aq:n:{session_id[:8]}"

    data = retry_markup(message_id).inline_keyboard[0][0].callback_data
    check(data)
    assert parse_retry_data(data) == message_id


# Feature: daily-capture-routines-natural-ask, Property 41: Telegram messages are split without breaking tags
# **Validates: Requirements 19.12, 34.3**
import html as _html
import re as _re

_TAGS = ["b", "i", "u", "s", "code"]
_word = st.text(alphabet="abcdefg hij\n<>&", min_size=1, max_size=40).map(_html.escape)


@st.composite
def st_html(draw):
    parts: list[str] = []
    stack: list[str] = []
    for _ in range(draw(st.integers(80, 400))):
        action = draw(st.sampled_from(["text", "text", "open", "close"]))
        if action == "open" and len(stack) < 4:
            tag = draw(st.sampled_from(_TAGS))
            stack.append(tag)
            parts.append(f"<{tag}>")
        elif action == "close" and stack:
            parts.append(f"</{stack.pop()}>")
        else:
            parts.append(draw(_word) + " " + "word " * draw(st.integers(0, 40)))
    parts.extend(f"</{t}>" for t in reversed(stack))
    return "".join(parts)


def _plain(chunk: str) -> str:
    return _re.sub(r"\s+", "", _html.unescape(_re.sub(r"</?[a-z]+>", "", chunk)))


def _balanced(chunk: str) -> bool:
    stack: list[str] = []
    for m in _re.finditer(r"<(/?)([a-z]+)>", chunk):
        if m.group(1):
            if not stack or stack.pop() != m.group(2):
                return False
        else:
            stack.append(m.group(2))
    return not stack


@settings(max_examples=100, deadline=None)
@given(text=st_html())
def test_property_41_html_split_keeps_tags_balanced(text):
    chunks = ui.split_telegram_html(text)
    assert chunks
    for chunk in chunks:
        assert len(chunk) <= 4096
        assert _balanced(chunk)
    assert "".join(_plain(c) for c in chunks) == _plain(text)
