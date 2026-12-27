"""Integration tests for the Telegram UI overhaul, part A (task 11.4).

The real application is built with ``main.build_application`` (fake token) and real
``telegram.Update`` objects go through ``process_update``. Only the HTTP layer of
``telegram.Bot`` and the external providers are replaced (see ``WiringHarness``).

Covers the Home_Card, capture confirmation with Hapus and Undo, the /ask answer
buttons and prompts, Mode Senyap, the allowlist gate and the command menu.

Requirements 13.1, 14.3.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from telegram import BotCommand, ForceReply

from app import main, texts
from app.capture.service import ST_ERROR, CaptureOutcome
from app.store import LOCAL_TZ
from app.ui import copy, prompts
from app.ui.ask_ui import bank_token
from tests.test_integration_wiring import ASK_ANSWER, AskRouter, WiringHarness
from tests.test_routing_followup import FOLLOWUP_ANSWER, OTHER_ID

HOME_CALLBACKS = ["nv:q", "nv:l", "nv:lm", "nv:rt", "nv:st", "nv:sx", "nv:c", "ag:new"]
BANK = "personal"
SAVED_REACTION = "\u270d"


@pytest.fixture
def h(tmp_path, monkeypatch):
    harness = WiringHarness(tmp_path, monkeypatch)
    harness.router = AskRouter()
    harness.app.bot_data["router"] = harness.router
    try:
        yield harness
    finally:
        harness.close()


# --- helpers ---


def calls(h, endpoint):
    return [d for e, d in h.api if e == endpoint]


def buttons(markup):
    """All InlineKeyboardButtons of a markup object, flattened."""
    if markup is None or not hasattr(markup, "inline_keyboard"):
        return []
    return [b for row in markup.inline_keyboard for b in row]


def callbacks(markup):
    return [b.callback_data for b in buttons(markup) if b.callback_data]


def labels(markup):
    return [b.text for b in buttons(markup)]


def all_callbacks(h):
    found = []
    for _, data in h.api:
        found.extend(callbacks(data.get("reply_markup")))
    return found


def toasts(h):
    return [d.get("text") for d in calls(h, "answerCallbackQuery")]


def reactions(h):
    return [repr(d.get("reaction")) for d in calls(h, "setMessageReaction")]


def session(h):
    return h.store.get_ask_session(datetime.now(LOCAL_TZ), h.settings.followup_idle_minutes)


def turns(h):
    s = session(h)
    return [] if s is None else h.store.get_turns(s.session_id)


def prompt_ids(h):
    return [int(k[len(prompts.PROMPT_PREFIX):]) for k, _ in h.store.settings_with_prefix(prompts.PROMPT_PREFIX)]


def run(coro_fn):
    asyncio.run(coro_fn())


def force_reply_sends(h):
    return [d for d in calls(h, "sendMessage") if isinstance(d.get("reply_markup"), ForceReply)]


# --- (1) Home_Card ---


@pytest.mark.parametrize("command", ["/menu", "/start", "/help"])
def test_commands_send_the_home_card(h, command):
    async def scenario():
        await h.asend(command, 1)
        sends = calls(h, "sendMessage")
        assert len(sends) == 1
        assert sends[0]["text"] == copy.HOME_TEXT
        assert callbacks(sends[0]["reply_markup"]) == HOME_CALLBACKS

    run(scenario)


# ag:new is handled by app.agent.handlers.agent_callback (answers a toast, no edit); it is
# registered with the application in task 10.1, so only its keyboard data is asserted here.
@pytest.mark.parametrize("data", [d for d in HOME_CALLBACKS if d != "ag:new"])
def test_home_button_edits_the_same_message(h, data):
    async def scenario():
        await h.atap(data, mid=800)
        edits = calls(h, "editMessageText")
        assert len(edits) == 1
        assert int(edits[0]["message_id"]) == 800
        assert copy.UNKNOWN_BUTTON not in toasts(h)
        assert len(calls(h, "answerCallbackQuery")) == 1
        prompts_sent = force_reply_sends(h)
        if data == "nv:q":
            assert len(prompts_sent) == 1
            assert len(prompt_ids(h)) == 1
        else:
            assert prompts_sent == []
            assert calls(h, "sendMessage") == []

    run(scenario)


def test_home_button_returns_to_the_card(h):
    async def scenario():
        await h.atap("nv:c", mid=801)
        await h.atap("nv:h", mid=801)
        edits = calls(h, "editMessageText")
        assert len(edits) == 1 and int(edits[0]["message_id"]) == 801
        assert edits[0]["text"] == copy.HOME_TEXT
        assert callbacks(edits[0]["reply_markup"]) == HOME_CALLBACKS
        assert copy.UNKNOWN_BUTTON not in toasts(h)

    run(scenario)


# --- (2) capture confirmation, Hapus and Undo ---


def test_text_capture_shows_confirmation_and_reaction(h):
    async def scenario():
        await h.asend("catatan biasa", 10)
        assert h.captured(10) is not None
        sends = calls(h, "sendMessage")
        assert len(sends) == 1
        assert "Tersimpan" in sends[0]["text"]
        markup = sends[0]["reply_markup"]
        assert callbacks(markup) == ["un:10", "ls:", "del:10"]
        assert labels(markup)[:3] == [copy.UNDO, copy.LAST_FIVE, copy.DELETE]
        copy_buttons = [b for b in buttons(markup) if b.copy_text is not None]
        assert len(copy_buttons) == 1
        assert copy_buttons[0].text == copy.CAPTURE_COPY_PATH
        assert copy_buttons[0].copy_text.text == h.captured(10).rel_path
        assert any(SAVED_REACTION in r for r in reactions(h))

    run(scenario)


def test_hapus_then_ya_hapus_deletes_the_file(h):
    async def scenario():
        await h.asend("catatan hapus", 11)
        assert len(h.notes()) == 1
        await h.atap("del:11")
        edits = calls(h, "editMessageText")
        assert edits[0]["text"] == copy.CAPTURE_DELETE_ASK
        assert labels(edits[0]["reply_markup"]) == [copy.CANCEL, copy.YES_DELETE]
        assert callbacks(edits[0]["reply_markup"]) == ["dn:11", "dy:11"]
        assert len(h.notes()) == 1
        await h.atap("dy:11")
        assert h.captured(11).deleted_at is not None
        assert h.notes() == []

    run(scenario)


def test_hapus_then_batal_keeps_the_file(h):
    async def scenario():
        await h.asend("catatan batal", 12)
        await h.atap("del:12")
        await h.atap("dn:12")
        assert h.captured(12).deleted_at is None
        assert len(h.notes()) == 1
        edits = calls(h, "editMessageText")
        assert "Tersimpan" in edits[0]["text"]
        assert callbacks(edits[0]["reply_markup"]) == ["un:12", "ls:", "del:12"]

    run(scenario)


def test_undo_deletes_the_latest_note(h):
    async def scenario():
        await h.asend("catatan undo", 13)
        assert len(h.notes()) == 1
        await h.atap("un:13")
        assert h.captured(13).deleted_at is not None
        assert h.notes() == []
        edits = calls(h, "editMessageText")
        assert edits and edits[0]["text"] == copy.CAPTURE_UNDONE.format(path=h.captured(13).rel_path)

    run(scenario)


# --- (3) /ask answer buttons, bank picker, continue prompt, expired prompt ---


def test_ask_answer_last_chunk_carries_the_buttons(h):
    async def scenario():
        out = await h.asend("/ask apa itu ERD", 20)
        assert any(ASK_ANSWER in t for t in out)
        keyboards = [
            d["reply_markup"]
            for d in calls(h, "sendMessage") + calls(h, "editMessageReplyMarkup")
            if d.get("reply_markup") is not None
        ]
        assert len(keyboards) == 1
        names = labels(keyboards[0])
        for label in (copy.ASK_BTN_CONTINUE, copy.ASK_BTN_BANK, copy.ASK_BTN_SAVE, copy.ASK_BTN_END):
            assert label in names

    run(scenario)


def test_bank_picker_then_pick_sets_the_session_bank(h):
    async def scenario():
        await h.asend("/ask apa itu ERD", 21)
        s = session(h)
        sid = s.session_id[:8]
        last_id = h.store.last_answer_message_id(s.session_id)
        await h.atap(f"aq:b:{sid}", mid=last_id)
        picker = [d["reply_markup"] for d in calls(h, "editMessageReplyMarkup")]
        assert picker
        token = bank_token(BANK)
        assert f"aq:s:{sid}:{token}" in callbacks(picker[-1])
        assert session(h).bank_id is None

        await h.atap(f"aq:s:{sid}:{token}", mid=last_id)
        assert session(h).bank_id == BANK
        assert copy.ASK_BANK_PICKED.format(bank=BANK) in toasts(h)

    run(scenario)


def test_continue_prompt_reply_is_a_followup_not_a_note(h):
    async def scenario():
        await h.asend("/ask apa itu ERD", 22)
        s = session(h)
        await h.atap(f"aq:c:{s.session_id[:8]}", mid=h.store.last_answer_message_id(s.session_id))
        assert len(force_reply_sends(h)) == 1
        (pid,) = prompt_ids(h)

        out = await h.asend("kalau yang itu?", 23, reply_to=pid)
        assert any(FOLLOWUP_ANSWER in t for t in out)
        assert [t.question for t in turns(h)] == ["apa itu ERD", "kalau yang itu?"]
        assert h.captured(23) is None
        assert h.notes() == []

    run(scenario)


def test_expired_prompt_reply_gets_the_notice_and_is_not_captured(h):
    async def scenario():
        old = datetime.now(timezone.utc) - timedelta(minutes=20)
        prompts.put_prompt(h.store, 5000, "ask", "", old)
        out = await h.asend("pertanyaan telat", 24, reply_to=5000)
        assert out == [copy.PROMPT_EXPIRED]
        assert h.captured(24) is None
        assert h.notes() == []
        assert h.router.calls == []

    run(scenario)


# --- (4) Mode Senyap ---


def test_quiet_mode_capture_only_reacts_and_off_restores_the_reply(h):
    async def scenario():
        await h.atap("nv:sx:q")
        assert prompts.is_quiet(h.store)

        out = await h.asend("catatan senyap", 30)
        assert out == []
        assert calls(h, "sendMessage") == []
        assert h.captured(30) is not None
        assert any(SAVED_REACTION in r for r in reactions(h))

        await h.atap("nv:sx:q")
        assert not prompts.is_quiet(h.store)
        out = await h.asend("catatan normal", 31)
        assert any("Tersimpan" in t for t in out)

    run(scenario)


def test_quiet_mode_failing_capture_still_replies(h):
    async def scenario():
        await h.atap("nv:sx:q")
        service = h.app.bot_data["capture_service"]

        async def failing(*args, **kwargs):
            return CaptureOutcome(ST_ERROR, message=texts.INTERNAL_ERROR)

        service.save_text = failing
        out = await h.asend("catatan gagal", 32)
        assert texts.INTERNAL_ERROR in out
        assert not any(SAVED_REACTION in r for r in reactions(h))

    run(scenario)


# --- (5) allowlist gate ---


def test_non_allowlisted_messages_and_callbacks_make_no_api_calls(h):
    async def scenario():
        h.api.clear()
        await h.asend("/menu", 40, user_id=OTHER_ID)
        await h.asend("catatan orang lain", 41, user_id=OTHER_ID)
        for data in ("nv:h", "nv:sx:q", "ln:x", "sq:x", "dy:41", "aq:c:abcd1234", "aq:b:abcd1234"):
            await h.atap(data, user_id=OTHER_ID)
        assert h.api == []
        assert h.captured(41) is None
        assert h.notes() == []
        assert not prompts.is_quiet(h.store)

    run(scenario)


# --- (6) startup registers the command menu ---


def test_post_init_registers_exactly_six_commands(h):
    async def scenario():
        await main.post_init(h.app)
        try:
            menus = calls(h, "setMyCommands")
            assert len(menus) == 1
            commands = menus[0]["commands"]
            assert all(isinstance(c, BotCommand) for c in commands)
            assert [c.command for c in commands] == [
                "menu", "ask", "catat", "tugas", "routine", "help"
            ]
        finally:
            await main.on_shutdown(h.app)

    run(scenario)
