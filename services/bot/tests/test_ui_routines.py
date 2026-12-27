"""Property test for routine list labels (telegram-ui-overhaul, task 8.2)."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

from hypothesis import given, settings, strategies as st

from app.routines import ui
from app.routines.model import Routine
from tests.conftest import assert_keyboard_ok
from tests.test_routine_ui import st_routine

NOW = datetime(2025, 3, 10, 1, 0, tzinfo=timezone.utc)

PREFIX = {"active": "\U0001f7e2", "paused": "\u23f8\ufe0f", "done": "\u2705"}
_RANK = {"active": 0, "paused": 1, "done": 2}

_special = st.sampled_from(
    ["<b>", "</b>", "&amp;", "<", ">", "&", '"', "'", "\n", "\r\n", "\t", "\U0001f600", "\U0001f468\u200d\U0001f4bb", "\u23f8\ufe0f", "\u2705"]
)
_name = st.one_of(
    st.text(min_size=1, max_size=80),
    st.lists(st.one_of(_special, st.text(max_size=8)), min_size=1, max_size=20).map("".join),
    st.text(alphabet="n", min_size=18, max_size=120),
)


@st.composite
def st_listed(draw):
    n = draw(st.integers(1, 12))
    ids = draw(st.lists(st.integers(1, 10**9), min_size=n, max_size=n, unique=True))
    out = []
    for i in ids:
        r = draw(st_routine(rid=i))
        out.append(replace(r, name=draw(_name)))
    return out


# Feature: telegram-ui-overhaul, Property 14: Routine list labels
# **Validates: Requirements 9.1**
@settings(max_examples=150, deadline=None)
@given(routines=st_listed())
def test_routine_list_labels(routines: list[Routine]):
    _, rows = ui.render_list(routines, NOW)
    markup = ui.to_inline_markup(rows)
    assert_keyboard_ok(markup)

    # "➕ Baru" is the last row and alone.
    assert rows[-1] == [(ui.NEW_LABEL, ui.cb_new())]
    assert markup.inline_keyboard[-1][0].callback_data == "rt:new"
    routine_buttons = [b for row in rows[:-1] for b in row]
    assert len(routine_buttons) == len(routines)
    assert all(d != "rt:new" for _, d in routine_buttons)

    ordered = ui.order_routines(routines)
    by_id = {r.id: r for r in routines}
    for (label, data), expected in zip(routine_buttons, ordered):
        r = by_id[expected.id]
        assert label.startswith(PREFIX[r.status] + " ")
        assert len(label) <= 20
        assert "\n" not in label and "\r" not in label
        parsed = ui.parse_callback(data)
        assert parsed is not None
        assert (parsed.prefix, parsed.action, parsed.routine_id) == ("rt", "o", r.id)

    # Order: active by next occurrence, then paused, then done.
    got = [ui.parse_callback(d).routine_id for _, d in routine_buttons]
    assert got == [r.id for r in ordered]
    ranks = [_RANK[by_id[i].status] for i in got]
    assert ranks == sorted(ranks)
    active = [by_id[i] for i in got if by_id[i].status == "active"]
    keys = [
        (r.next_run_at is None, r.next_run_at if r.next_run_at else NOW) for r in active
    ]
    assert keys == sorted(keys)
