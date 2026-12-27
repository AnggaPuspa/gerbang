"""Example tests for app/ui/home.py: command menu, Home_Card, screens, handlers.

Validates: Requirements 1.1, 1.2, 1.3, 2.1, 2.2, 2.3, 2.4, 2.5, 13.1
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from telegram import BotCommand, ForceReply, InlineKeyboardMarkup

from app import texts
from app.memory.hindsight import Fact
from app.store import Store
from app.ui import copy, home, kit, nav, prompts
from app.ui.nav import Screen
from tests.conftest import FakeBot, FakeClock, FakeMessage, FakeQuery
from tests.test_ask import FakeReader, FakeRouter

NOW = datetime(2025, 1, 1, 8, 0, 0, tzinfo=timezone.utc)


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "bot.db"))
    yield s
    s.close()


@pytest.fixture(autouse=True)
def _registries():
    """Keep the home screens and ask handler registered, whatever other tests did."""
    saved_screens = dict(nav.SCREENS)
    saved_handlers = dict(prompts._HANDLERS)
    for key, builder in (
        ("h", home._home_builder),
        ("c", home._commands_builder),
        ("l", home._last_builder),
        ("q", home._ask_builder),
    ):
        nav.SCREENS[key] = builder
    prompts._HANDLERS[home.ASK_KIND] = home._ask_prompt_handler
    prompts.bind_store(None)
    yield
    nav.SCREENS.clear()
    nav.SCREENS.update(saved_screens)
    prompts._HANDLERS.clear()
    prompts._HANDLERS.update(saved_handlers)
    prompts.bind_store(None)


def _labels(rows):
    return [[b.text for b in row] for row in rows]


def _callbacks(rows):
    return [[b.callback_data for b in row] for row in rows]


def _ctx(store, bot=None, **extra):
    bot_data = {"store": store, "clock": FakeClock(NOW), **extra}
    return SimpleNamespace(
        bot=bot, application=SimpleNamespace(bot_data=bot_data, bot=bot), bot_data=bot_data
    )


# --- command menu -----------------------------------------------------------


def test_menu_commands_order_and_limits():
    assert [c.command for c in home.MENU_COMMANDS] == [
        "menu", "ask", "catat", "tugas", "routine", "help",
    ]
    for cmd in home.MENU_COMMANDS:
        assert isinstance(cmd, BotCommand)
        assert re.fullmatch(r"[a-z0-9_]{1,32}", cmd.command)
        assert 1 <= len(cmd.description) <= 256


def test_register_bot_commands_uses_default_scope():
    calls = []

    class Bot:
        async def set_my_commands(self, *args, **kwargs):
            calls.append((args, kwargs))

    _run(home.register_bot_commands(SimpleNamespace(bot=Bot())))
    assert calls == [((home.MENU_COMMANDS,), {})]


def test_register_bot_commands_fails_soft_with_one_warning(caplog):
    class Bot:
        async def set_my_commands(self, *args, **kwargs):
            raise RuntimeError("token 123:SECRET")

    with caplog.at_level(logging.WARNING, logger=home.log.name):
        _run(home.register_bot_commands(SimpleNamespace(bot=Bot())))
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "RuntimeError" in warnings[0].getMessage()
    assert "SECRET" not in caplog.text


# --- Home_Card --------------------------------------------------------------


def test_home_card_text_and_grid():
    s = home.home_screen()
    assert s.parse_mode == "HTML"
    lines = s.text.split("\n")
    assert lines[0] == "<b>🧠 Recall</b>"
    assert len(lines) == 2
    assert _labels(s.rows) == [
        ["💬 Tanya Memori", "📝 5 Catatan Terakhir"],
        ["🎓 Kuliah / LMS", "⏰ Rutinitas"],
        ["📚 Belajar", "⚙️ Status & Model"],
        ["📖 Semua Perintah", "🆕 Obrolan Baru"],
    ]
    assert _callbacks(s.rows) == [
        ["nv:q", "nv:l"],
        ["nv:lm", "nv:rt"],
        ["nv:st", "nv:sx"],
        ["nv:c", "ag:new"],
    ]
    assert isinstance(kit.markup(s.rows), InlineKeyboardMarkup)


def test_home_buttons_resolve_to_registered_screens_or_other_modules():
    for row in home.home_screen().rows:
        for b in row:
            if b.callback_data == "ag:new":
                continue
            key = kit.parse_nv(b.callback_data)[0]
            if key in {"q", "l", "c", "h"}:
                assert key in nav.SCREENS


@pytest.mark.parametrize("handler", [home.start_command, home.menu_command, home.help_command])
def test_start_menu_help_send_home_card(handler):
    msg = FakeMessage("/x")
    _run(handler(SimpleNamespace(effective_message=msg), SimpleNamespace()))
    assert len(msg.replies) == 1
    reply = msg.replies[0]
    assert reply.text == copy.HOME_TEXT
    assert reply.parse_mode == "HTML"
    assert _callbacks(reply.reply_markup.inline_keyboard) == _callbacks(home.home_screen().rows)


def test_handlers_ignore_update_without_message():
    update = SimpleNamespace(effective_message=None)
    for handler in (home.start_command, home.menu_command, home.help_command, home.unknown_command):
        _run(handler(update, SimpleNamespace()))


def test_unknown_command_is_short_and_points_to_menu():
    msg = FakeMessage("/zzz")
    _run(home.unknown_command(SimpleNamespace(effective_message=msg), SimpleNamespace()))
    assert [r.text for r in msg.replies] == ["Perintah nggak dikenal. Buka /menu ya."]
    assert len(msg.replies[0].text.splitlines()) <= 2
    assert "/menu" in msg.replies[0].text


# --- all commands -----------------------------------------------------------


def test_all_commands_screen_lists_every_command_and_goes_back():
    s = home.commands_screen()
    for cmd in (
        "menu", "ask", "selesai", "catat", "last", "undo", "routine", "tugas", "jadwal",
        "materi", "lms", "matkul", "refresher", "quiz", "jawab", "status", "model", "help",
    ):
        assert f"/{cmd}" in s.text
    assert "<pertanyaan>" not in s.text  # angle brackets are escaped for HTML
    assert _callbacks(s.rows) == [["nv:h"]]
    assert s.rows[0][0].text == copy.BACK


def test_nv_c_edits_in_place():
    msg = FakeMessage(message_id=9, chat_id=42)
    query = FakeQuery("nv:c", msg)
    _run(nav.nv_callback(SimpleNamespace(callback_query=query), _ctx(None)))
    assert len(query.answers) == 1
    assert msg.edits and msg.edits[0]["text"] == copy.ALL_COMMANDS_TEXT
    assert msg.replies == []


def test_nv_h_returns_home_card():
    msg = FakeMessage(message_id=9, chat_id=42)
    query = FakeQuery("nv:h", msg)
    _run(nav.nv_callback(SimpleNamespace(callback_query=query), _ctx(None)))
    assert msg.edits[0]["text"] == copy.HOME_TEXT


# --- 5 recent notes ---------------------------------------------------------


def test_nv_l_shows_same_data_as_last_escaped(store):
    store.insert_capture(1, "notes/a.md", "text", "satu <b>x</b> & dua", "2025-01-01T08:00:00+08:00")
    store.insert_capture(2, "notes/b.md", "text", "kedua", "2025-01-01T09:00:00+08:00")
    expected = home.escape_html(home.format_last(store.last_captures(5)))
    msg = FakeMessage(message_id=9, chat_id=42)
    query = FakeQuery("nv:l", msg)
    _run(nav.nv_callback(SimpleNamespace(callback_query=query), _ctx(store)))
    edit = msg.edits[0]
    assert edit["text"] == expected
    assert "&lt;b&gt;x&lt;/b&gt; &amp; dua" in edit["text"]
    assert "<b>" not in edit["text"]
    assert _callbacks(edit["reply_markup"].inline_keyboard) == [["nv:h"]]
    assert msg.replies == []


def test_nv_l_empty_store(store):
    msg = FakeMessage(message_id=9, chat_id=42)
    query = FakeQuery("nv:l", msg)
    _run(nav.nv_callback(SimpleNamespace(callback_query=query), _ctx(store)))
    assert msg.edits[0]["text"] == texts.LAST_EMPTY


def test_last_screen_limits_to_five(store):
    for i in range(7):
        store.insert_capture(i + 1, f"notes/{i}.md", "text", f"p{i}", f"2025-01-01T0{i}:00:00+08:00")
    text = home.last_screen(store).text
    assert "5. " in text and "6. " not in text


# --- ask prompt -------------------------------------------------------------


def test_nv_q_sends_force_reply_stores_prompt_and_answers_once(store):
    bot = FakeBot()
    msg = FakeMessage(message_id=9, chat_id=42)
    query = FakeQuery("nv:q", msg)
    _run(nav.nv_callback(SimpleNamespace(callback_query=query), _ctx(store, bot)))
    assert len(query.answers) == 1
    sends = [kw for name, kw in bot.calls if name == "send_message"]
    assert len(sends) == 1
    assert sends[0]["chat_id"] == 42
    assert sends[0]["text"] == copy.ASK_PROMPT_TEXT
    assert isinstance(sends[0]["reply_markup"], ForceReply)
    prompt_id = bot.sent[0].message_id
    found = prompts.get_prompt(store, prompt_id, NOW)
    assert found is not None
    prompt, expired = found
    assert prompt.kind == "ask" and not expired
    # the tapped message is edited in place with a way back
    assert msg.edits[0]["text"] == copy.ASK_PROMPT_SCREEN
    assert _callbacks(msg.edits[0]["reply_markup"].inline_keyboard) == [["nv:h"]]


def test_nv_q_without_store_gives_toast_and_no_edit():
    bot = FakeBot()
    msg = FakeMessage(message_id=9, chat_id=42)
    query = FakeQuery("nv:q", msg)
    _run(nav.nv_callback(SimpleNamespace(callback_query=query), _ctx(None, bot)))
    assert [a[0] for a in query.answers] == [copy.BUTTON_ERROR]
    assert msg.edits == []


def _ask_context(store, reader, router):
    settings = SimpleNamespace(followup_max_turns=5, followup_idle_minutes=30)
    bot_data = {
        "store": store,
        "clock": FakeClock(NOW),
        "hindsight": reader,
        "router": router,
        "settings": settings,
    }
    return SimpleNamespace(application=SimpleNamespace(bot_data=bot_data, bot=FakeBot()))


def test_reply_to_ask_prompt_runs_ask_pipeline(store):
    prompts.put_prompt(store, 500, "ask", "", NOW)
    reader = FakeReader(discovered=("personal",), data={"personal": [Fact("1", "Nama saya Budi")]})
    router = FakeRouter("Kamu Budi.")
    msg = FakeMessage("siapa saya", message_id=77, chat_id=42, reply_to=500)
    update = SimpleNamespace(effective_message=msg)
    _run(prompts.ui_input_handler(update, _ask_context(store, reader, router)))
    assert msg.replies, "the answer is sent as a reply"
    assert "Budi" in msg.replies[0].text
    assert router.messages is not None
    assert "Pertanyaan: siapa saya" in router.messages[-1]["content"]
    assert prompts.get_prompt(store, 500, NOW) is None  # consumed


def test_reply_to_ask_prompt_matches_ask_command_output(store):
    from app.memory import ask

    data = {"personal": [Fact("1", "Nama saya Budi")]}
    via_command = FakeMessage("/ask siapa saya", message_id=1, chat_id=42)
    _run(ask.ask_command(
        SimpleNamespace(effective_message=via_command),
        _ask_context(store, FakeReader(discovered=("personal",), data=data), FakeRouter("Kamu Budi.")),
    ))
    prompts.put_prompt(store, 501, "ask", "", NOW)
    via_prompt = FakeMessage("siapa saya", message_id=2, chat_id=42, reply_to=501)
    _run(prompts.ui_input_handler(
        SimpleNamespace(effective_message=via_prompt),
        _ask_context(store, FakeReader(discovered=("personal",), data=data), FakeRouter("Kamu Budi.")),
    ))
    assert [r.text for r in via_prompt.replies] == [r.text for r in via_command.replies]


def test_empty_ask_reply_gives_usage(store):
    prompts.put_prompt(store, 502, "ask", "", NOW)
    msg = FakeMessage(None, message_id=3, chat_id=42, reply_to=502)
    _run(prompts.ui_input_handler(
        SimpleNamespace(effective_message=msg),
        _ask_context(store, FakeReader(), FakeRouter()),
    ))
    assert msg.replies and msg.replies[0].text == texts.ASK_USAGE


def test_expired_ask_prompt_gets_notice_not_answer(store):
    prompts.put_prompt(store, 503, "ask", "", datetime(2024, 12, 31, 23, 0, tzinfo=timezone.utc))
    msg = FakeMessage("siapa saya", message_id=4, chat_id=42, reply_to=503)
    router = FakeRouter("x")
    _run(prompts.ui_input_handler(
        SimpleNamespace(effective_message=msg),
        _ask_context(store, FakeReader(), router),
    ))
    assert [r.text for r in msg.replies] == [copy.PROMPT_EXPIRED]
    assert router.messages is None


def test_texts_kept_for_existing_importers():
    assert texts.HELP_TEXT and texts.UNKNOWN_COMMAND
