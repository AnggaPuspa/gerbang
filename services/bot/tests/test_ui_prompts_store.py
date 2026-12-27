"""Example tests for UI prompts, Quiet_Mode and the Store settings helpers.
Validates: Requirements 12.1, 14.4, 14.5
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from telegram import ForceReply

from tests.conftest import FakeBot, FakeClock, FakeMessage

from app.store import Store
from app.ui import prompts
from app.ui.copy import PROMPT_EXPIRED

T0 = datetime(2025, 1, 1, 8, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "state" / "bot.db"))
    yield s
    s.close()


@pytest.fixture(autouse=True)
def _clean_registry():
    prompts._HANDLERS.clear()
    prompts.bind_store(None)
    yield
    prompts._HANDLERS.clear()
    prompts.bind_store(None)


def _context(store, clock):
    return SimpleNamespace(application=SimpleNamespace(bot_data={"store": store, "clock": clock}))


def test_delete_setting_and_prefix(store):
    store.set_setting("uip:1", "a")
    store.set_setting("uip:2", "b")
    store.set_setting("uipx", "c")
    store.set_setting("UIP:3", "d")
    store.set_setting("other", "e")
    assert store.settings_with_prefix("uip:") == [("uip:1", "a"), ("uip:2", "b")]
    store.delete_setting("uip:1")
    store.delete_setting("missing")
    assert store.get_setting("uip:1") is None
    assert store.settings_with_prefix("uip:") == [("uip:2", "b")]


def test_prompt_valid_within_15_minutes(store):
    prompts.put_prompt(store, 10, "ask", "ref1", T0)
    found = prompts.get_prompt(store, 10, T0 + timedelta(minutes=15))
    assert found is not None
    prompt, expired = found
    assert (prompt.kind, prompt.ref) == ("ask", "ref1")
    assert expired is False
    assert store.get_setting("uip:10") is not None


def test_prompt_expired_after_15_minutes_but_found(store):
    prompts.put_prompt(store, 10, "ask", "ref1", T0)
    found = prompts.get_prompt(store, 10, T0 + timedelta(minutes=15, seconds=1))
    assert found is not None and found[1] is True
    assert prompts.get_prompt(store, 10, T0 + timedelta(hours=23)) is not None


def test_prompt_missing_and_corrupt_return_none(store):
    assert prompts.get_prompt(store, 99, T0) is None
    store.set_setting("uip:5", "not json")
    assert prompts.get_prompt(store, 5, T0) is None


def test_purge_after_24_hours(store):
    prompts.put_prompt(store, 1, "ask", "", T0)
    prompts.put_prompt(store, 2, "ask", "", T0 + timedelta(hours=2))
    store.set_setting("keep_me", "x")
    assert prompts.purge_prompts(store, T0 + timedelta(hours=24)) == 0
    assert prompts.purge_prompts(store, T0 + timedelta(hours=24, seconds=1)) == 1
    assert prompts.get_prompt(store, 1, T0) is None
    assert prompts.get_prompt(store, 2, T0) is not None
    assert store.get_setting("keep_me") == "x"


def test_delete_prompt(store):
    prompts.put_prompt(store, 3, "ask", "", T0)
    prompts.delete_prompt(store, 3)
    assert prompts.get_prompt(store, 3, T0) is None


def test_ask_for_input_sends_force_reply_and_stores(store):
    bot = FakeBot(first_id=40)
    sent = asyncio.run(
        prompts.ask_for_input(bot, 7, "Tulis pertanyaan", "ask", "r", "Ketik di sini", store=store)
    )
    call = bot.calls[0][1]
    assert call["chat_id"] == 7 and call["text"] == "Tulis pertanyaan"
    markup = call["reply_markup"]
    assert isinstance(markup, ForceReply)
    assert markup.input_field_placeholder == "Ketik di sini"
    found = prompts.get_prompt(store, sent.message_id, datetime.now(timezone.utc))
    assert found is not None and found[0].kind == "ask" and found[1] is False


def test_ask_for_input_uses_bound_store(store):
    prompts.bind_store(store)
    bot = FakeBot()
    sent = asyncio.run(prompts.ask_for_input(bot, 1, "t", "lms_search", "", "p"))
    assert store.get_setting(f"uip:{sent.message_id}") is not None


def test_ui_input_handler_normal_path(store):
    clock = FakeClock(T0)
    prompts.put_prompt(store, 77, "followup", "abc", T0)
    clock.advance(minutes=5)
    seen = []

    async def handler(update, context, ref):
        seen.append((update.effective_message.text, ref))

    prompts.register_prompt_handler("followup", handler)
    msg = FakeMessage("jawaban saya", reply_to=77)
    update = SimpleNamespace(effective_message=msg)
    asyncio.run(prompts.ui_input_handler(update, _context(store, clock)))
    assert seen == [("jawaban saya", "abc")]
    assert msg.replies == []
    assert store.get_setting("uip:77") is None


def test_ui_input_handler_expired_path(store):
    clock = FakeClock(T0)
    prompts.put_prompt(store, 77, "followup", "abc", T0)
    clock.advance(minutes=16)
    seen = []

    async def handler(update, context, ref):
        seen.append(ref)

    prompts.register_prompt_handler("followup", handler)
    msg = FakeMessage("terlambat", reply_to=77)
    asyncio.run(prompts.ui_input_handler(SimpleNamespace(effective_message=msg), _context(store, clock)))
    assert seen == []
    assert [r.text for r in msg.replies] == [PROMPT_EXPIRED]
    assert store.get_setting("uip:77") is None


def test_ui_input_handler_unknown_prompt_does_nothing(store):
    clock = FakeClock(T0)
    msg = FakeMessage("halo", reply_to=123)
    asyncio.run(prompts.ui_input_handler(SimpleNamespace(effective_message=msg), _context(store, clock)))
    assert msg.replies == []


def test_quiet_mode_default_and_persistence(tmp_path):
    path = str(tmp_path / "state" / "bot.db")
    s = Store(path)
    try:
        assert prompts.is_quiet(s) is False
        prompts.set_quiet(s, True)
        assert prompts.is_quiet(s) is True
    finally:
        s.close()
    s = Store(path)
    try:
        assert prompts.is_quiet(s) is True
        prompts.set_quiet(s, False)
        assert prompts.is_quiet(s) is False
    finally:
        s.close()
    s = Store(path)
    try:
        assert prompts.is_quiet(s) is False
        assert s.get_setting("ui_quiet_mode") == "0"
    finally:
        s.close()
