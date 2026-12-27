"""Property and example tests for the command menu and the Home_Card (app/ui/home.py).

Complements tests/test_ui_home_examples.py (implementer examples) with Property 1, the
PRD grid check through ``assert_keyboard_ok``, a cross-handler card comparison, the
unknown-command shape and the check that the removed commands stay registered.
"""
from __future__ import annotations

import asyncio
import logging
import re
from types import SimpleNamespace

import pytest
from hypothesis import given, strategies as st
from telegram import BotCommand, InlineKeyboardMarkup
from telegram.error import BadRequest, NetworkError, TelegramError, TimedOut
from telegram.ext import CommandHandler

from app import main
from app.ui import copy, home, kit
from tests.conftest import FakeMessage, assert_keyboard_ok

EXPECTED_ORDER = ["menu", "ask", "catat", "tugas", "routine", "help"]
NAME_RE = re.compile(r"^[a-z0-9_]{1,32}$")


def _run(coro):
    return asyncio.run(coro)


# --- Property 1 -------------------------------------------------------------

# Exception factories: set_my_commands succeeds (None) or raises one of these types.
_FAILURES = [
    lambda m: RuntimeError(m),
    lambda m: ValueError(m),
    lambda m: OSError(m),
    lambda m: TimeoutError(m),
    lambda m: ConnectionError(m),
    lambda m: KeyError(m),
    lambda m: asyncio.TimeoutError(m),
    lambda m: TelegramError(m),
    lambda m: NetworkError(m),
    lambda m: TimedOut(m),
    lambda m: BadRequest(m),
]

_SECRET_ALPHABET = st.characters(whitelist_categories=("Nd",), max_codepoint=0x7A)


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@given(
    failure=st.one_of(st.none(), st.integers(0, len(_FAILURES) - 1)),
    secret=st.text(_SECRET_ALPHABET, min_size=8, max_size=30),
    attrs=st.booleans(),
)
def test_property_1_menu_commands_are_valid(failure, secret, attrs):
    """# Feature: telegram-ui-overhaul, Property 1: Menu commands are valid

    **Validates: Requirements 1.1, 1.2, 1.3, 1.4, 2.1, 2.4**
    """
    sent: list[tuple[tuple, dict]] = []

    class Bot:
        async def set_my_commands(self, *args, **kwargs):
            sent.append((args, kwargs))
            if failure is not None:
                raise _FAILURES[failure](f"token {secret}")
            return True

    application = SimpleNamespace(bot=Bot())
    if attrs:  # extra attributes on the stub must not matter
        application.bot_data = {}
        application.post_init = None

    handler = _ListHandler()
    home.log.addHandler(handler)
    try:
        _run(home.register_bot_commands(application))  # must never raise
    finally:
        home.log.removeHandler(handler)

    # exactly one call, default scope, no language code
    assert len(sent) == 1
    args, kwargs = sent[0]
    assert kwargs == {}
    assert len(args) == 1
    commands = list(args[0])

    assert len(commands) == 6
    assert all(isinstance(c, BotCommand) for c in commands)
    assert [c.command for c in commands] == EXPECTED_ORDER
    for c in commands:
        assert NAME_RE.fullmatch(c.command)
        assert 1 <= len(c.description) <= 256

    warnings = [r for r in handler.records if r.levelno >= logging.WARNING]
    if failure is None:
        assert warnings == []
    else:
        assert len(warnings) == 1  # one warning, no secret
        message = warnings[0].getMessage()
        assert type(_FAILURES[failure]("x")).__name__ in message
        assert secret not in message


# --- Home_Card --------------------------------------------------------------

# Labels exactly as in the PRD (Requirement 2.1, 2.2), as escapes to keep this file ASCII-safe.
PRD_GRID = [
    ["\U0001f4ac Tanya Memori", "\U0001f4dd 5 Catatan Terakhir"],
    ["\U0001f393 Kuliah / LMS", "\u23f0 Rutinitas"],
    ["\U0001f4da Belajar", "\u2699\ufe0f Status & Model"],
    ["\U0001f4d6 Semua Perintah", "\U0001f195 Obrolan Baru"],
]


def test_home_card_keyboard_matches_prd_and_layout_rules():
    screen = home.home_screen()
    markup = kit.markup(screen.rows)
    assert isinstance(markup, InlineKeyboardMarkup)
    assert_keyboard_ok(markup)
    assert [[b.text for b in row] for row in markup.inline_keyboard] == PRD_GRID
    # two columns in every row
    assert [len(row) for row in markup.inline_keyboard] == [2, 2, 2, 2]
    # every button navigates through nv:, except the agent "new chat" button
    for row in markup.inline_keyboard:
        for b in row:
            if b.callback_data == "ag:new":
                continue
            assert kit.parse_nv(b.callback_data)


def test_home_card_has_bold_title_and_one_line_description():
    lines = home.home_screen().text.split("\n")
    assert len(lines) == 2
    assert re.fullmatch(r"<b>.+</b>", lines[0])
    assert lines[1].strip() and "<" not in lines[1]


def test_start_menu_help_give_identical_cards():
    cards = []
    for handler in (home.start_command, home.menu_command, home.help_command):
        msg = FakeMessage("/x")
        _run(handler(SimpleNamespace(effective_message=msg), SimpleNamespace()))
        assert len(msg.replies) == 1
        r = msg.replies[0]
        assert_keyboard_ok(r.reply_markup)
        cards.append((r.text, r.parse_mode, r.reply_markup.to_dict()))
    assert cards[0] == cards[1] == cards[2]
    assert cards[0][0] == home.home_screen().text


def test_unknown_command_reply_is_at_most_two_lines_and_mentions_menu():
    msg = FakeMessage("/zzz")
    _run(home.unknown_command(SimpleNamespace(effective_message=msg), SimpleNamespace()))
    assert len(msg.replies) == 1
    text = msg.replies[0].text
    assert 1 <= len(text.splitlines()) <= 2
    assert "/menu" in text
    assert getattr(msg.replies[0], "reply_markup", None) is None
    # it must not list the commands
    for cmd in ("/ask", "/catat", "/tugas", "/routine", "/last", "/undo"):
        assert cmd not in text


# --- removed commands stay registered (Requirement 1.4) ----------------------

KEPT_COMMANDS = [
    "last", "undo", "jadwal", "materi", "lms", "matkul",
    "refresher", "quiz", "jawab", "status", "model", "selesai",
]


class _StubApplication:
    """Application stand-in that records handlers instead of dispatching."""

    def __init__(self) -> None:
        self.handlers: list[tuple[object, int]] = []
        self.error_handlers: list[object] = []

    def add_handler(self, handler, group: int = 0) -> None:
        self.handlers.append((handler, group))

    def add_error_handler(self, callback, block: bool = True) -> None:
        self.error_handlers.append(callback)


def _registered_commands() -> set[str]:
    app = _StubApplication()
    settings = SimpleNamespace(allowed_user_id=1)
    main.register_handlers(app, settings, store=None)
    names: set[str] = set()
    for handler, _group in app.handlers:
        if isinstance(handler, CommandHandler):
            names |= set(handler.commands)
    return names


@pytest.mark.parametrize("command", KEPT_COMMANDS)
def test_removed_commands_still_have_a_handler(command):
    assert command in _registered_commands()


def test_kept_commands_are_not_in_the_menu():
    menu = {c.command for c in home.MENU_COMMANDS}
    assert menu.isdisjoint(set(KEPT_COMMANDS) | {"start"})
    assert copy.UNKNOWN_COMMAND_HINT  # the fallback text exists for anything else


def test_start_is_still_registered_but_not_in_the_menu():
    assert "start" in _registered_commands()
    assert "start" not in {c.command for c in home.MENU_COMMANDS}
