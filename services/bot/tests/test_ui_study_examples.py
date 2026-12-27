"""Example tests for app/ui/study_hub.py: hub screen, quiz buttons, sq: callbacks, picker return.

Validates: Requirements 7.1, 7.2, 7.3, 7.4, 7.5, 13.4
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import texts
from app.store import Store
from app.study import courses, refresher
from app.study.courses import Scope
from app.ui import copy, kit, nav, study_hub
from tests.conftest import FakeMessage, FakeQuery, assert_keyboard_ok
from tests.test_study_flows import GOOD, FakeBot, FakeReader, FakeRouter


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


@pytest.fixture(autouse=True)
def _registry():
    saved = dict(nav.SCREENS)
    nav.SCREENS["st"] = study_hub._hub_builder
    yield
    nav.SCREENS.clear()
    nav.SCREENS.update(saved)


def _bot_data(store, router=None, reader=None):
    return {
        "store": store,
        "router": router or FakeRouter(GOOD, GOOD, GOOD),
        "hindsight": reader or FakeReader(),
        "settings": SimpleNamespace(bridge_db_path="missing.db"),
        "allowed_user_id": 1,
    }


def _ctx(store, bot=None, **kw):
    data = _bot_data(store, **kw)
    return SimpleNamespace(
        application=SimpleNamespace(bot_data=data), bot=bot or FakeBot(), bot_data=data, args=None
    )


def _tap(data, ctx, *, message_id=1):
    """Run sq_callback for a tap on `data` and return (query, message)."""
    message = FakeMessage(message_id=message_id)
    query = FakeQuery(data, message)
    update = SimpleNamespace(callback_query=query, effective_message=message)
    _run(study_hub.sq_callback(update, ctx))
    return query, message


def _callbacks(rows):
    return [[b.callback_data for b in row] for row in rows]


def _labels(rows):
    return [[b.text for b in row] for row in rows]


# --- hub screen ---------------------------------------------------------------------
def test_hub_screen_without_scope():
    scr = study_hub.hub_screen(None)
    assert scr.parse_mode == "HTML"
    assert scr.text.startswith(f"<b>{copy.STUDY_HUB_TITLE}</b>")
    assert "semua matkul" in scr.text
    assert _labels(scr.rows) == [
        ["📖 Refresher", "❓ Kuis"],
        ["🎓 Pilih Matkul"],
        [copy.BACK],
    ]
    assert _callbacks(scr.rows) == [["sq:r", "sq:n"], ["sq:p"], ["nv:h"]]
    assert_keyboard_ok(kit.markup(scr.rows))


def test_hub_screen_shows_scope_label_escaped():
    scr = study_hub.hub_screen(Scope("matkul", "A<b>&C"))
    assert "A&lt;b&gt;&amp;C" in scr.text and "A<b>&C" not in scr.text
    assert "Semua Matkul" in study_hub.hub_screen(Scope("all")).text


def test_nv_st_edits_hub_in_place_with_current_scope(store):
    courses.set_scope(store, Scope("matkul", "basisdata"))
    message = FakeMessage(message_id=9)
    query = FakeQuery("nv:st", message)
    ctx = SimpleNamespace(bot_data=_bot_data(store), bot=FakeBot())
    _run(nav.nv_callback(SimpleNamespace(callback_query=query), ctx))
    assert len(query.answers) == 1
    assert len(message.edits) == 1 and message.replies == []
    assert "basisdata" in message.edits[0]["text"]
    assert_keyboard_ok(message.edits[0]["reply_markup"])


# --- quiz message buttons -------------------------------------------------------------
def test_quiz_markup_layout():
    m = study_hub.quiz_markup()
    assert_keyboard_ok(m)
    rows = m.inline_keyboard
    assert _callbacks(rows) == [["sq:n", "sq:m"], ["sq:a"]]
    assert _labels(rows) == [["➡️ Kuis Lagi", "🎓 Ganti Matkul"], ["👁 Lihat Jawaban"]]
    assert rows[0][0].style == kit.PRIMARY and rows[0][1].style is None


@pytest.mark.parametrize("quiz_only", [True, False])
def test_send_study_attaches_quiz_buttons(store, quiz_only):
    bot = FakeBot()
    status = _run(
        refresher.send_study(
            bot, 1, store, FakeReader(), FakeRouter(GOOD), quiz_only=quiz_only,
            scope=Scope("all"),
        )
    )
    assert status == "sent"
    markup = bot.sent[0][1]
    assert _callbacks(markup.inline_keyboard) == [["sq:n", "sq:m"], ["sq:a"]]
    assert store.get_active_quiz().quiz_message_id == 101


def test_refresher_without_quiz_has_no_buttons(store):
    bot = FakeBot()
    status = _run(
        refresher.send_study(bot, 1, store, FakeReader(), FakeRouter("x", "y"), scope=Scope("all"))
    )
    assert status == "sent" and bot.sent[0][1] is None and store.get_active_quiz() is None


# --- sq:a ---------------------------------------------------------------------------
def _active_quiz(store, message_id=50, answer="Diagram <entitas> & relasi"):
    store.set_active_quiz(message_id, "Apa itu ERD?", answer, ["src"], "2025-01-01T08:00:00+08:00")


def test_sq_a_replies_with_escaped_answer_and_keeps_quiz_open(store):
    _active_quiz(store)
    query, message = _tap("sq:a", _ctx(store), message_id=50)
    assert len(query.answers) == 1 and query.answers[0][0] is None
    assert len(message.replies) == 1
    reply = message.replies[0]
    assert "Diagram &lt;entitas&gt; &amp; relasi" in reply.text
    assert reply.parse_mode == "HTML"
    assert store.get_active_quiz().answered_at is None


def test_sq_a_stale_after_new_quiz_changes_nothing(store):
    _active_quiz(store, message_id=50)
    _active_quiz(store, message_id=60, answer="jawaban baru")
    query, message = _tap("sq:a", _ctx(store), message_id=50)
    assert query.answers == [(copy.STALE_BUTTON, {})]
    assert message.replies == []
    quiz = store.get_active_quiz()
    assert quiz.quiz_message_id == 60 and quiz.answered_at is None


def test_sq_a_without_active_quiz_is_stale(store):
    query, message = _tap("sq:a", _ctx(store), message_id=50)
    assert query.answers == [(copy.STALE_BUTTON, {})] and message.replies == []


def test_free_text_answer_still_marks_answered(store):
    """Showing the answer does not change /jawab: grading still works afterwards."""
    _active_quiz(store, message_id=50)
    _tap("sq:a", _ctx(store), message_id=50)
    assert store.get_active_quiz().answered_at is None
    router = FakeRouter("Benar!")
    ctx = _ctx(store, router=router)
    msg = FakeMessage("/jawab Diagram", message_id=70)
    ctx.args = ["Diagram"]
    _run(refresher.jawab_command(SimpleNamespace(effective_message=msg), ctx))
    assert store.get_active_quiz().answered_at is not None


# --- sq:n, sq:r (same pipelines as /quiz and /refresher) -------------------------------
def test_sq_n_sends_a_new_quiz_and_leaves_the_tapped_message(store):
    courses.set_scope(store, Scope("matkul", "datamining"))
    ctx = _ctx(store)
    query, message = _tap("sq:n", ctx, message_id=5)
    assert query.answers == [(copy.STUDY_PREPARING, {})]
    assert message.edits == [] and message.replies == []
    text, markup = ctx.bot.sent[0]
    assert "❓" in text and "datamining" in text
    assert _callbacks(markup.inline_keyboard)[0] == ["sq:n", "sq:m"]
    assert store.get_active_quiz().quiz_message_id == 101


def test_sq_r_sends_a_refresher(store):
    courses.set_scope(store, Scope("all"))
    ctx = _ctx(store)
    query, message = _tap("sq:r", ctx)
    assert len(query.answers) == 1
    assert "Refresher" in ctx.bot.sent[0][0] and message.edits == []


def test_sq_n_without_scope_opens_the_picker_as_new_message(store):
    ctx = _ctx(store)
    query, message = _tap("sq:n", ctx)
    assert len(query.answers) == 1 and ctx.bot.sent == []
    assert len(message.replies) == 1
    keyboard = message.replies[0].reply_markup.inline_keyboard
    assert all(b.callback_data.startswith("mk:q:") for row in keyboard for b in row)


def test_sq_m_sends_a_quiz_picker_as_new_message(store):
    courses.set_scope(store, Scope("matkul", "datamining"))
    query, message = _tap("sq:m", _ctx(store))
    assert len(query.answers) == 1 and message.edits == []
    assert len(message.replies) == 1
    callbacks = [b.callback_data for row in message.replies[0].reply_markup.inline_keyboard for b in row]
    assert callbacks[0] == "mk:q:a" and all(c.startswith("mk:q:") for c in callbacks)


# --- hub picker round trip -----------------------------------------------------------------
def test_sq_p_turns_the_hub_into_a_picker_with_a_way_back(store):
    query, message = _tap("sq:p", _ctx(store))
    assert len(query.answers) == 1 and len(message.edits) == 1
    markup = message.edits[0]["reply_markup"]
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert "mk:h:a" in callbacks and "mk:h:c:" + courses.course_token("datamining") in callbacks
    assert callbacks[-1] == "nv:st"
    assert not any(c.startswith(("mk:s", "mk:q", "mk:r")) for c in callbacks)


def test_choosing_a_course_returns_to_the_hub(store):
    ctx = _ctx(store)
    token = courses.course_token("basisdata")
    message = FakeMessage(message_id=3)
    query = FakeQuery(f"mk:h:c:{token}", message)
    _run(courses.matkul_callback(SimpleNamespace(callback_query=query), ctx))
    assert len(query.answers) == 1
    assert courses.get_scope(store) == Scope("matkul", "basisdata")
    assert len(message.edits) == 1 and ctx.bot.sent == []
    assert message.edits[0]["text"].startswith(f"<b>{copy.STUDY_HUB_TITLE}</b>")
    assert "basisdata" in message.edits[0]["text"]
    assert _callbacks(message.edits[0]["reply_markup"].inline_keyboard)[1] == ["sq:p"]


def test_choosing_all_matkul_from_the_hub_picker(store):
    courses.set_scope(store, Scope("matkul", "basisdata"))
    query = FakeQuery("mk:h:a", FakeMessage(message_id=3))
    _run(courses.matkul_callback(SimpleNamespace(callback_query=query), _ctx(store)))
    assert courses.get_scope(store) == Scope("all")
    assert texts.SCOPE_ALL_LABEL in query.message.edits[0]["text"]


def test_hub_picker_with_stale_course_keeps_the_picker(store):
    query = FakeQuery("mk:h:c:deadbeef", FakeMessage(message_id=3))
    _run(courses.matkul_callback(SimpleNamespace(callback_query=query), _ctx(store)))
    assert courses.get_scope(store) is None
    assert texts.MATKUL_STALE in query.message.edits[0]["text"]


def test_existing_picker_purposes_have_no_back_row():
    cl = courses.CourseList((courses.CourseFolder("a", 1, 1),))
    for purpose in ("s", "q", "r"):
        _, markup = courses.build_picker(cl, 0, None, purpose)
        assert "nv:st" not in [b.callback_data for row in markup.inline_keyboard for b in row]
    _, markup = courses.build_picker(cl, 0, None, courses.HUB_PURPOSE)
    assert markup.inline_keyboard[-1][0].callback_data == "nv:st"


# --- robustness -------------------------------------------------------------------------------
def test_unknown_sq_action_answers_once_with_a_toast(store):
    query, _ = _tap("sq:zz", _ctx(store))
    assert query.answers == [(copy.UNKNOWN_BUTTON, {})]


def test_sq_callback_never_raises_and_answers_once_on_error(store):
    ctx = _ctx(store)
    ctx.application.bot_data.pop("store")
    query, _ = _tap("sq:a", ctx)
    assert query.answers == [(copy.BUTTON_ERROR, {})]


def test_sq_pattern_matches_only_sq_data():
    import re

    assert re.match(study_hub.SQ_PATTERN, "sq:n") and not re.match(study_hub.SQ_PATTERN, "nv:st")
