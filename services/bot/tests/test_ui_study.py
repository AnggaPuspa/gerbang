"""Tests for the study hub and the quiz-message buttons (task 6.2).

Complements tests/test_ui_study_examples.py (which has the implementer's examples):
exact hub text, the post-quiz keyboard rules, ``sq:a`` as a new message that leaves the
quiz open for grading, and Property 13 (quiz part).

Validates: Requirements 7.1, 7.3, 7.4, 13.4
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from hypothesis import given, strategies as st

from app.store import Store
from app.study import refresher
from app.study.courses import Scope
from app.ui import copy, kit, study_hub
from tests.conftest import FakeMessage, FakeQuery, assert_keyboard_ok
from tests.test_study_flows import GOOD, FakeBot, FakeReader, FakeRouter


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


def _ctx(store, *, router=None):
    data = {
        "store": store,
        "router": router or FakeRouter(GOOD, GOOD, GOOD),
        "hindsight": FakeReader(),
        "settings": SimpleNamespace(bridge_db_path="missing.db"),
        "allowed_user_id": 1,
    }
    return SimpleNamespace(
        application=SimpleNamespace(bot_data=data), bot=FakeBot(), bot_data=data, args=None
    )


def _tap(data, ctx, *, message_id):
    message = FakeMessage(message_id=message_id)
    query = FakeQuery(data, message)
    _run(study_hub.sq_callback(SimpleNamespace(callback_query=query, effective_message=message), ctx))
    return query, message


def _quiz(store, message_id=50, answer="Diagram <entitas> & relasi"):
    store.set_active_quiz(message_id, "Apa itu ERD?", answer, ["src"], "2025-01-01T08:00:00+08:00")


def _all_tables(store):
    """Every table row of the store, as one comparable value."""
    return list(store._conn.iterdump())


# --- hub text and buttons (Requirements 7.1, 13.2) ---------------------------------------


def test_hub_text_has_title_scope_line_and_note():
    scr = study_hub.hub_screen(Scope("matkul", "basisdata"))
    lines = scr.text.split("\n")
    assert lines == [
        f"<b>{copy.STUDY_HUB_TITLE}</b>",
        "Matkul aktif: <b>basisdata</b>",
        f"<i>{copy.STUDY_HUB_NOTE}</i>",
    ]


@pytest.mark.parametrize("scope", [None, Scope("all"), Scope("matkul", "datamining")])
def test_hub_keyboard_is_valid_for_every_scope(scope):
    scr = study_hub.hub_screen(scope)
    assert_keyboard_ok(kit.markup(scr.rows))
    buttons = [b for row in scr.rows for b in row]
    assert {b.callback_data for b in buttons} == {"sq:r", "sq:n", "sq:p", "nv:h"}
    assert all(len(b.callback_data) <= 64 for b in buttons)


# --- post-quiz keyboard (Requirement 7.3) ----------------------------------------------------


def test_quiz_markup_has_exactly_one_primary_and_it_is_next_quiz():
    markup = study_hub.quiz_markup()
    assert_keyboard_ok(markup)
    buttons = [b for row in markup.inline_keyboard for b in row]
    primaries = [b for b in buttons if b.style == kit.PRIMARY]
    assert len(primaries) == 1
    assert primaries[0].text == copy.STUDY_BTN_QUIZ_AGAIN and primaries[0].callback_data == "sq:n"
    assert [[b.text for b in row] for row in markup.inline_keyboard] == [
        [copy.STUDY_BTN_QUIZ_AGAIN, copy.STUDY_BTN_CHANGE],
        [copy.STUDY_BTN_SHOW_ANSWER],
    ]


# --- sq:a (Requirement 7.4) ------------------------------------------------------------------


def test_sq_a_is_a_new_message_not_an_edit_and_sends_nothing_else(store):
    _quiz(store)
    ctx = _ctx(store)
    query, message = _tap("sq:a", ctx, message_id=50)
    assert message.edits == [] and ctx.bot.sent == []
    assert len(message.replies) == 1 and query.answers == [(None, {})]
    assert message.replies[0].text == copy.STUDY_ANSWER_REVEAL.format(
        answer="Diagram &lt;entitas&gt; &amp; relasi"
    )


def test_sq_a_can_be_tapped_twice_and_quiz_stays_unanswered(store):
    _quiz(store)
    ctx = _ctx(store)
    before = _all_tables(store)
    _, first = _tap("sq:a", ctx, message_id=50)
    _, second = _tap("sq:a", ctx, message_id=50)
    assert len(first.replies) == 1 and len(second.replies) == 1
    assert _all_tables(store) == before


def test_reply_to_quiz_still_grades_after_showing_the_answer(store):
    _quiz(store)
    _tap("sq:a", _ctx(store), message_id=50)
    router = FakeRouter("Benar!")
    ctx = _ctx(store, router=router)
    reply = FakeMessage("Diagram entitas", message_id=71, reply_to=50)
    assert refresher.is_quiz_reply(reply, store)
    _run(refresher.quiz_reply_handler(SimpleNamespace(effective_message=reply), ctx))
    assert store.get_active_quiz().answered_at is not None


# --- Property 13: Stale buttons change nothing (quiz part) -------------------------------------

_TEXT = st.text(alphabet="abcdefg <>&1", min_size=1, max_size=40)
_IDS = st.integers(min_value=1, max_value=10_000)


# Feature: telegram-ui-overhaul, Property 13: Stale buttons change nothing
# **Validates: Requirements 7.4, 13.4**
@given(
    active_id=_IDS,
    tapped_id=_IDS,
    has_quiz=st.booleans(),
    answered=st.booleans(),
    question=_TEXT,
    answer=_TEXT,
)
def test_property_stale_sq_a_changes_nothing(active_id, tapped_id, has_quiz, answered, question, answer):
    if has_quiz and tapped_id == active_id:
        tapped_id = active_id + 1  # the tapped message is not the active quiz message
    s = Store(":memory:")
    try:
        if has_quiz:
            s.set_active_quiz(active_id, question, answer, ["src"], "2025-01-01T08:00:00+08:00")
            if answered:
                s.mark_quiz_answered("2025-01-01T09:00:00+08:00")
        before_quiz = s.get_active_quiz()
        before = _all_tables(s)
        ctx = _ctx(s)
        query, message = _tap("sq:a", ctx, message_id=tapped_id)
        assert query.answers == [(copy.STALE_BUTTON, {})]
        assert message.replies == [] and message.edits == [] and ctx.bot.sent == []
        assert s.get_active_quiz() == before_quiz
        assert _all_tables(s) == before
    finally:
        s.close()
