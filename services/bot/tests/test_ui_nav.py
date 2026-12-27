"""Example tests for app/ui/nav.py: screens, edit fallbacks and nv_callback errors.

Validates: Requirements 13.1, 13.4
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from telegram import InlineKeyboardMarkup
from telegram.error import BadRequest, NetworkError

from app.ui import kit, nav
from app.ui.copy import BUTTON_ERROR, UNKNOWN_BUTTON
from app.ui.nav import Screen, UiContext
from tests.conftest import FakeBot, FakeClock, FakeMessage


class NavQuery:
    """Callback query with scripted edit_message_text failures."""

    def __init__(self, data: str = "nv:t", message: Any = None) -> None:
        self.id = "q1"
        self.data = data
        self.message = message if message is not None else FakeMessage(message_id=7, chat_id=42)
        self.answers: list[tuple[Any, ...]] = []
        self.edits: list[dict[str, Any]] = []
        self.edit_errors: list[Exception] = []
        self.answer_error: Exception | None = None

    async def answer(self, text: str | None = None, **kw: Any) -> None:
        self.answers.append((text, kw))
        if self.answer_error is not None:
            raise self.answer_error

    async def edit_message_text(self, text: str, **kw: Any) -> None:
        self.edits.append({"text": text, **kw})
        if self.edit_errors:
            raise self.edit_errors.pop(0)


@pytest.fixture(autouse=True)
def _registry():
    saved = dict(nav.SCREENS)
    nav.SCREENS.clear()
    yield
    nav.SCREENS.clear()
    nav.SCREENS.update(saved)


def _screen(text: str = "<b>Hai</b>") -> Screen:
    return Screen(text, [[kit.btn("« Kembali", kit.nv("h"))]])


def _run(coro):
    return asyncio.run(coro)


def _update(query):
    return SimpleNamespace(callback_query=query)


def _context(**bot_data):
    return SimpleNamespace(bot_data=bot_data, bot=FakeBot())


# --- Screen / registry -------------------------------------------------------


def test_screen_defaults_to_html():
    assert Screen("x", []).parse_mode == "HTML"


def test_screen_decorator_registers_builder():
    @nav.screen("zz")
    async def build(ctx, args):
        return _screen()

    assert nav.SCREENS["zz"] is build


# --- edit_screen -------------------------------------------------------------


def test_edit_screen_edits_in_place_with_preview_disabled_and_markup():
    q = NavQuery()
    _run(nav.edit_screen(q, _screen()))
    assert len(q.edits) == 1
    edit = q.edits[0]
    assert edit["text"] == "<b>Hai</b>"
    assert edit["parse_mode"] == "HTML"
    assert edit["link_preview_options"].is_disabled is True
    assert isinstance(edit["reply_markup"], InlineKeyboardMarkup)


def test_edit_screen_ignores_not_modified():
    q = NavQuery()
    q.edit_errors = [BadRequest("Message is not modified: specified new message content")]
    _run(nav.edit_screen(q, _screen()))
    assert len(q.edits) == 1
    assert q.message.replies == []


@pytest.mark.parametrize(
    "reason",
    ["Message to edit not found", "Message can't be edited", "message_id_invalid"],
)
def test_edit_screen_sends_new_message_when_old_one_is_gone(reason):
    q = NavQuery()
    q.edit_errors = [BadRequest(reason)]
    _run(nav.edit_screen(q, _screen()))
    assert len(q.message.replies) == 1
    reply = q.message.replies[0]
    assert reply.text == "<b>Hai</b>"
    assert reply.parse_mode == "HTML"


def test_edit_screen_gone_message_without_reply_text_uses_bot():
    bot = FakeBot()
    message = SimpleNamespace(chat_id=42, message_id=7)  # inaccessible: no reply_text
    q = NavQuery(message=message)
    q.get_bot = lambda: bot
    q.edit_errors = [BadRequest("Message to edit not found")]
    _run(nav.edit_screen(q, _screen()))
    assert bot.names() == ["send_message"]
    assert bot.calls[0][1]["chat_id"] == 42


def test_edit_screen_falls_back_to_plain_text_when_html_rejected():
    q = NavQuery()
    q.edit_errors = [BadRequest("Can't parse entities: unsupported start tag")]
    _run(nav.edit_screen(q, _screen("<b>Hai</b> &amp; dunia")))
    assert len(q.edits) == 2
    assert q.edits[1]["parse_mode"] is None
    assert "<b>" not in q.edits[1]["text"]
    assert "Hai" in q.edits[1]["text"]
    assert "&amp;" not in q.edits[1]["text"]
    assert q.edits[1]["reply_markup"] is q.edits[0]["reply_markup"] or isinstance(
        q.edits[1]["reply_markup"], InlineKeyboardMarkup
    )


def test_edit_screen_plain_fallback_also_ignores_not_modified():
    q = NavQuery()
    q.edit_errors = [BadRequest("Can't parse entities"), BadRequest("Message is not modified")]
    _run(nav.edit_screen(q, _screen()))  # must not raise
    assert len(q.edits) == 2


@pytest.mark.parametrize(
    "error", [NetworkError("down"), BadRequest("something else"), RuntimeError("boom")]
)
def test_edit_screen_never_raises(error):
    q = NavQuery()
    q.edit_errors = [error]
    _run(nav.edit_screen(q, _screen()))
    assert q.message.replies == []


def test_edit_screen_invalid_keyboard_does_not_raise_or_edit():
    too_wide = [[kit.btn("a", "x:1")] * 4]
    q = NavQuery()
    _run(nav.edit_screen(q, Screen("t", too_wide)))
    assert q.edits == []


def test_edit_screen_without_rows_sends_no_markup():
    q = NavQuery()
    _run(nav.edit_screen(q, Screen("t", [])))
    assert "reply_markup" not in q.edits[0]


# --- send_screen -------------------------------------------------------------


def test_send_screen_via_message_reply_text():
    msg = FakeMessage(chat_id=5)
    _run(nav.send_screen(msg, _screen()))
    reply = msg.replies[0]
    assert reply.text == "<b>Hai</b>"
    assert reply.parse_mode == "HTML"
    assert reply.link_preview_options.is_disabled is True
    assert isinstance(reply.reply_markup, InlineKeyboardMarkup)


def test_send_screen_via_bot_uses_chat_id_kw():
    bot = FakeBot()
    sent = _run(nav.send_screen(bot, _screen(), chat_id=9))
    assert bot.names() == ["send_message"]
    assert bot.calls[0][1]["chat_id"] == 9
    assert sent.chat_id == 9


def test_send_screen_plain_fallback_when_html_rejected():
    bot = FakeBot()
    bot.fail_next = BadRequest("Can't parse entities")
    _run(nav.send_screen(bot, _screen("<b>Hai</b>"), chat_id=9))
    assert bot.names() == ["send_message", "send_message"]
    second = bot.calls[1][1]
    assert second["text"] == "Hai"
    assert second["parse_mode"] is None


def test_send_screen_propagates_other_errors():
    bot = FakeBot()
    bot.fail_next = NetworkError("down")
    with pytest.raises(NetworkError):
        _run(nav.send_screen(bot, _screen(), chat_id=9))


# --- nv_callback -------------------------------------------------------------


def test_nv_callback_builds_edits_and_answers_once():
    seen: dict[str, Any] = {}

    @nav.screen("t")
    async def build(ctx: UiContext, args: tuple[str, ...]) -> Screen:
        seen["ctx"], seen["args"] = ctx, args
        return _screen("<b>Tugas</b>")

    clock = FakeClock(datetime(2025, 3, 4, 5, 6, tzinfo=timezone.utc))
    q = NavQuery("nv:t:1:2")
    context = _context(clock=clock)
    _run(nav.nv_callback(_update(q), context))
    assert q.answers == [(None, {})]
    assert q.edits[0]["text"] == "<b>Tugas</b>"
    assert seen["args"] == ("1", "2")
    ctx = seen["ctx"]
    assert ctx.now == clock.now()
    assert ctx.chat_id == 42
    assert ctx.message is q.message
    assert ctx.bot is context.bot
    assert ctx.bot_data is context.bot_data


def test_nv_callback_now_defaults_to_utc_without_clock():
    seen: dict[str, Any] = {}

    @nav.screen("t")
    async def build(ctx, args):
        seen["now"] = ctx.now
        return _screen()

    _run(nav.nv_callback(_update(NavQuery("nv:t")), _context()))
    assert seen["now"].tzinfo is not None
    assert seen["now"].utcoffset().total_seconds() == 0


def test_nv_callback_unknown_key_toasts_and_changes_nothing():
    q = NavQuery("nv:nope")
    _run(nav.nv_callback(_update(q), _context()))
    assert q.answers == [(UNKNOWN_BUTTON, {})]
    assert q.edits == []
    assert q.message.replies == []


@pytest.mark.parametrize("data", ["xx:1", "", None])
def test_nv_callback_non_nv_data_toasts_unknown(data):
    q = NavQuery(data)
    _run(nav.nv_callback(_update(q), _context()))
    assert q.answers == [(UNKNOWN_BUTTON, {})]
    assert q.edits == []


def test_nv_callback_builder_error_toasts_and_changes_nothing(caplog):
    @nav.screen("t")
    async def build(ctx, args):
        raise RuntimeError("secret-token-123")

    q = NavQuery("nv:t")
    with caplog.at_level("DEBUG"):
        _run(nav.nv_callback(_update(q), _context()))
    assert q.answers == [(BUTTON_ERROR, {})]
    assert q.edits == []
    assert "secret-token-123" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_nv_callback_builder_returning_non_screen_toasts_error():
    @nav.screen("t")
    async def build(ctx, args):
        return "not a screen"

    q = NavQuery("nv:t")
    _run(nav.nv_callback(_update(q), _context()))
    assert q.answers == [(BUTTON_ERROR, {})]
    assert q.edits == []


def test_nv_callback_survives_answer_failure_and_still_edits():
    @nav.screen("t")
    async def build(ctx, args):
        return _screen()

    q = NavQuery("nv:t")
    q.answer_error = BadRequest("Query is too old")
    _run(nav.nv_callback(_update(q), _context()))
    assert len(q.answers) == 1
    assert len(q.edits) == 1


def test_nv_callback_edit_failure_does_not_raise_and_answers_once():
    @nav.screen("t")
    async def build(ctx, args):
        return _screen()

    q = NavQuery("nv:t")
    q.edit_errors = [NetworkError("down")]
    _run(nav.nv_callback(_update(q), _context()))
    assert len(q.answers) == 1


def test_nv_callback_without_callback_query_is_a_noop():
    _run(nav.nv_callback(SimpleNamespace(callback_query=None), _context()))
