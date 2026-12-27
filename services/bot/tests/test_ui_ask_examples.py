"""Example tests for task 4.1: sources quote, answer keyboard, bank picker, continue prompt.

Requirements 4.1 to 4.6, 13.4. Property tests live in tests/test_ui_ask.py (task 4.2).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import datetime
from types import SimpleNamespace

import pytest
from telegram import ForceReply
from telegram.constants import InlineKeyboardButtonLimit
from telegram.ext import CallbackQueryHandler

from app import texts
from app.memory import session_ui
from app.memory.session_ui import AQ_PATTERN, answer_markup, session_callback
from app.store import LOCAL_TZ, Store, to_local_iso
from app.telegram_format import (
    format_sources_quote,
    render_ask_html,
    split_telegram_html,
)
from app.ui import ask_ui, copy
from app.ui.prompts import PROMPT_PREFIX, ui_input_handler
from tests.conftest import FakeBot, FakeMessage, FakeQuery, assert_keyboard_ok
from tests.test_ask import FakeReader
from tests.test_routing_followup import (  # noqa: F401  (fixture helpers)
    ANSWER_ID,
    CHAT_ID,
    FOLLOWUP_ANSWER,
    Harness,
)

SESSION_MAX_TURNS = 5
IDLE = 30
_TAG = re.compile(r"</?([a-zA-Z][a-zA-Z0-9-]*)(?:\s[^>]*)?>")


def _balanced(chunk: str) -> bool:
    stack: list[str] = []
    for m in _TAG.finditer(chunk):
        name = m.group(1).lower()
        if m.group(0).startswith("</"):
            if not stack or stack.pop() != name:
                return False
        else:
            stack.append(name)
    return not stack


def _labels(markup):
    return [[b.text for b in row] for row in markup.inline_keyboard]


def _buttons(markup):
    return [b for row in markup.inline_keyboard for b in row]


# --- format_sources_quote -------------------------------------------------------------


def test_sources_quote_shape_and_escaping():
    out = format_sources_quote(["personal", "tugas<kuliah>", "personal", "", "a&b"])
    assert out == (
        "<blockquote expandable><b>Sumber · 3 bank</b>\n"
        "personal\ntugas&lt;kuliah&gt;\na&amp;b</blockquote>"
    )


def test_sources_quote_empty_for_no_banks():
    assert format_sources_quote([]) == ""
    assert format_sources_quote(["", "  "]) == ""


def test_render_ask_html_ends_with_one_quote_and_no_italic_footer():
    out = render_ask_html("Halo **dunia**", ["personal", "notes"])
    assert out.startswith("Halo <b>dunia</b>\n\n<blockquote expandable>")
    assert out.endswith("personal\nnotes</blockquote>")
    assert out.count("<blockquote") == 1
    assert "<i>Sumber" not in out


def test_render_ask_html_without_banks_has_no_quote():
    assert render_ask_html("Halo", []) == "Halo"


# --- splitting keeps the expandable quote balanced --------------------------------------


def test_split_closes_and_reopens_expandable_quote():
    banks = [f"bank-{i:03d}-" + "x" * 40 for i in range(120)]
    html = render_ask_html("Jawaban singkat.", banks)
    assert len(html) > 4096
    chunks = split_telegram_html(html)
    assert len(chunks) >= 2
    for chunk in chunks:
        assert len(chunk) <= 4096
        assert _balanced(chunk)
    assert chunks[0].endswith("</blockquote>")
    assert chunks[1].startswith("<blockquote expandable>")
    assert all(c.count("<blockquote") == c.count("</blockquote>") for c in chunks)
    # no bank name is lost
    joined = "\n".join(chunks)
    assert all(bank in joined for bank in banks)


def test_split_long_answer_then_quote_stays_balanced_with_small_limit():
    body = "\n".join(f"Baris **penting** nomor {i} tentang ERD." for i in range(80))
    html = render_ask_html(body, ["personal", "courses", "notes"])
    chunks = split_telegram_html(html, 400)
    assert len(chunks) > 3
    for chunk in chunks:
        assert len(chunk) <= 400
        assert _balanced(chunk)
        assert chunk.count("<blockquote expandable>") <= 1


# --- answer keyboard --------------------------------------------------------------------


def test_answer_keyboard_layout():
    sid = "0123456789abcdef"
    markup = answer_markup(sid, "Ini jawaban pertama. Ini kalimat kedua.")
    assert_keyboard_ok(markup)
    assert _labels(markup) == [
        [copy.ASK_BTN_CONTINUE, copy.ASK_BTN_BANK],
        [copy.ASK_BTN_SAVE],
        [copy.ASK_BTN_END, copy.ASK_BTN_COPY],
    ]
    cont, bank = markup.inline_keyboard[0]
    assert cont.callback_data == "aq:c:01234567" and cont.style == "primary"
    assert bank.callback_data == "aq:b:01234567" and bank.style is None
    assert markup.inline_keyboard[1][0].callback_data == "aq:n:01234567"
    end, copy_button = markup.inline_keyboard[2]
    assert end.callback_data == "aq:e:01234567"
    assert copy_button.copy_text.text == "Ini jawaban pertama. Ini kalimat kedua."
    # unchanged helpers still agree with the new keyboard
    assert session_ui.cb_end(sid) == end.callback_data
    assert session_ui.cb_note(sid) == "aq:n:01234567"


def test_answer_keyboard_without_text_has_no_copy_button():
    markup = answer_markup("0123456789abcdef")
    assert_keyboard_ok(markup)
    assert _labels(markup)[2] == [copy.ASK_BTN_END]


def test_copy_summary_takes_first_sentences_within_limit():
    limit = InlineKeyboardButtonLimit.MAX_COPY_TEXT
    sentence = "Kalimat nomor {} berisi penjelasan yang cukup panjang."
    answer = " ".join(sentence.format(i) for i in range(30))
    summary = ask_ui.copy_summary(answer)
    assert 0 < len(summary) <= limit
    assert summary.startswith(sentence.format(0))
    assert summary.endswith(".")  # cut on a sentence boundary
    assert answer.startswith(summary)


def test_copy_summary_cuts_one_very_long_sentence():
    limit = InlineKeyboardButtonLimit.MAX_COPY_TEXT
    assert len(ask_ui.copy_summary("kata " * 500)) <= limit


def test_copy_summary_is_plain_text():
    summary = ask_ui.copy_summary("**Tebal** dan `kode` & lain.\n\nParagraf dua.")
    assert "**" not in summary and "`" not in summary and "<" not in summary
    assert "\n" not in summary
    assert "Tebal" in summary


# --- bank picker keyboard -----------------------------------------------------------------


def test_bank_token_is_sha1_prefix_and_resolves():
    assert ask_ui.bank_token("personal") == hashlib.sha1(b"personal").hexdigest()[:8]
    banks = ["personal", "courses", "notes"]
    assert ask_ui.resolve_bank_token(ask_ui.bank_token("courses"), banks) == "courses"
    assert ask_ui.resolve_bank_token("deadbeef", banks) is None


def test_picker_keyboard_limits_banks_and_rows():
    banks = [f"bank-{i}" for i in range(20)]
    markup, shown = ask_ui.picker_keyboard("0123456789abcdef", banks, None)
    assert_keyboard_ok(markup)
    assert shown == ask_ui.MAX_PICKER_BANKS == 12
    rows = markup.inline_keyboard
    assert rows[0][0].callback_data == "aq:s:01234567:_"
    assert rows[-1][0].callback_data == "aq:r:01234567"
    assert all(len(r) <= 3 for r in rows)
    bank_buttons = [b for r in rows[1:-1] for b in r]
    assert len(bank_buttons) == 12


def test_picker_marks_current_bank_and_cuts_long_labels():
    long_name = "a-very-long-bank-name-that-overflows"
    markup, _ = ask_ui.picker_keyboard("0123456789abcdef", ["personal", long_name], "personal")
    assert_keyboard_ok(markup)
    labels = [b.text for r in markup.inline_keyboard[1:-1] for b in r]
    assert labels[0] == "✓ personal"
    assert all(len(label) <= 20 for label in labels)


# --- Store.set_session_bank -----------------------------------------------------------------


def _store_with_session(bank=None):
    store = Store(":memory:")
    now = datetime.now(LOCAL_TZ)
    session = store.open_ask_session(
        bank, "Q", "A", [101], to_local_iso(now), SESSION_MAX_TURNS, question_message_id=7
    )
    return store, session, now


def test_set_session_bank_updates_only_the_bank():
    store, session, now = _store_with_session()
    try:
        before_active = store.get_ask_session(now, IDLE).last_active_at
        assert store.set_session_bank(session.session_id, "courses") is True
        current = store.get_ask_session(now, IDLE)
        assert current.bank_id == "courses"
        assert current.last_active_at == before_active
        assert len(store.get_turns(session.session_id)) == 1
        assert store.set_session_bank(session.session_id, None) is True
        assert store.get_ask_session(now, IDLE).bank_id is None
    finally:
        store.close()


def test_set_session_bank_unknown_session_changes_nothing():
    store, session, now = _store_with_session("personal")
    try:
        assert store.set_session_bank("not-the-session", "x") is False
        assert store.get_ask_session(now, IDLE).bank_id == "personal"
        store.end_ask_session()
        assert store.set_session_bank(session.session_id, "x") is False
    finally:
        store.close()


# --- session_callback: c, b, s, r --------------------------------------------------------------


def _ctx(store, bot, reader=None):
    settings = SimpleNamespace(followup_max_turns=SESSION_MAX_TURNS, followup_idle_minutes=IDLE)
    bot_data = {"store": store, "settings": settings}
    if reader is not None:
        bot_data["hindsight"] = reader
    return SimpleNamespace(bot=bot, application=SimpleNamespace(bot_data=bot_data))


def _tap(ctx, data, message_id=101):
    query = FakeQuery(data, FakeMessage(message_id=message_id, chat_id=1))
    asyncio.run(session_callback(SimpleNamespace(callback_query=query), ctx))
    return query


def _reader(*banks):
    return FakeReader(discovered=banks or ("personal", "courses", "notes"))


def _toasts(query):
    return [text for text, _ in query.answers]


def test_continue_sends_force_reply_and_remembers_prompt():
    store, session, _ = _store_with_session()
    try:
        bot = FakeBot()
        query = _tap(_ctx(store, bot), f"aq:c:{session.session_id[:8]}")
        assert len(query.answers) == 1
        names = bot.names()
        assert names == ["send_message"]
        sent = bot.calls[0][1]
        assert isinstance(sent["reply_markup"], ForceReply)
        assert sent["text"] == copy.ASK_FOLLOWUP_PROMPT
        stored = store.settings_with_prefix(PROMPT_PREFIX)
        assert len(stored) == 1
        key, value = stored[0]
        assert key == f"{PROMPT_PREFIX}{bot.sent[0].message_id}"
        data = json.loads(value)
        assert data["k"] == "followup" and data["r"] == session.session_id[:8]
    finally:
        store.close()


def test_picker_opens_with_discovered_banks_and_all_option():
    store, session, _ = _store_with_session()
    try:
        bot = FakeBot()
        query = _tap(_ctx(store, bot, _reader()), f"aq:b:{session.session_id[:8]}")
        assert bot.names() == ["edit_message_reply_markup"]
        markup = bot.calls[0][1]["reply_markup"]
        assert_keyboard_ok(markup)
        data = [b.callback_data for b in _buttons(markup)]
        sid = session.session_id[:8]
        assert data[0] == f"aq:s:{sid}:_"
        for bank in ("personal", "courses", "notes"):
            assert f"aq:s:{sid}:{ask_ui.bank_token(bank)}" in data
        assert data[-1] == f"aq:r:{sid}"
        assert _toasts(query) == [None]
    finally:
        store.close()


def test_picker_with_many_banks_shows_twelve_and_a_note():
    store, session, _ = _store_with_session()
    try:
        bot = FakeBot()
        banks = tuple(f"bank-{i:02d}" for i in range(15))
        query = _tap(_ctx(store, bot, _reader(*banks)), f"aq:b:{session.session_id[:8]}")
        markup = bot.calls[0][1]["reply_markup"]
        picked = [b for b in _buttons(markup) if b.callback_data.startswith("aq:s:")]
        assert len(picked) == 1 + 12
        assert _toasts(query) == [copy.ASK_BANK_PICKER_MORE.format(shown=12, total=15)]
    finally:
        store.close()


def test_pick_bank_sets_session_bank_toasts_and_restores_answer_keyboard():
    store, session, now = _store_with_session()
    try:
        bot = FakeBot()
        sid = session.session_id[:8]
        token = ask_ui.bank_token("courses")
        before = store.get_ask_session(now, IDLE).last_active_at
        query = _tap(_ctx(store, bot, _reader()), f"aq:s:{sid}:{token}")
        assert store.get_ask_session(now, IDLE).bank_id == "courses"
        assert store.get_ask_session(now, IDLE).last_active_at == before
        assert _toasts(query) == [copy.ASK_BANK_PICKED.format(bank="courses")]
        assert bot.names() == ["edit_message_reply_markup"]
        restored = bot.calls[0][1]["reply_markup"]
        assert_keyboard_ok(restored)
        assert restored.inline_keyboard[0][0].callback_data == f"aq:c:{sid}"
        # the copy button is rebuilt from the stored answer
        assert restored.inline_keyboard[2][1].copy_text.text == "A"
    finally:
        store.close()


def test_pick_all_banks_clears_the_bank():
    store, session, now = _store_with_session("personal")
    try:
        bot = FakeBot()
        query = _tap(_ctx(store, bot, _reader()), f"aq:s:{session.session_id[:8]}:_")
        assert store.get_ask_session(now, IDLE).bank_id is None
        assert _toasts(query) == [copy.ASK_BANK_PICKED_ALL]
        assert bot.names() == ["edit_message_reply_markup"]
    finally:
        store.close()


def test_pick_unknown_token_changes_nothing():
    store, session, now = _store_with_session("personal")
    try:
        bot = FakeBot()
        query = _tap(_ctx(store, bot, _reader()), f"aq:s:{session.session_id[:8]}:deadbeef")
        assert store.get_ask_session(now, IDLE).bank_id == "personal"
        assert _toasts(query) == [copy.ASK_BANK_GONE]
        assert bot.calls == []
    finally:
        store.close()


def test_back_from_picker_restores_answer_keyboard_without_changing_bank():
    store, session, now = _store_with_session("personal")
    try:
        bot = FakeBot()
        _tap(_ctx(store, bot), f"aq:r:{session.session_id[:8]}")
        assert store.get_ask_session(now, IDLE).bank_id == "personal"
        assert bot.names() == ["edit_message_reply_markup"]
        assert_keyboard_ok(bot.calls[0][1]["reply_markup"])
    finally:
        store.close()


@pytest.mark.parametrize("kind", ["c", "b", "r", "s", "e", "n"])
def test_stale_session_prefix_answers_notice_and_changes_nothing(kind):
    store, session, now = _store_with_session("personal")
    try:
        bot = FakeBot()
        stale = "00000000" if session.session_id[:8] != "00000000" else "11111111"
        data = f"aq:s:{stale}:_" if kind == "s" else f"aq:{kind}:{stale}"
        before = store.get_ask_session(now, IDLE)
        query = _tap(_ctx(store, bot, _reader()), data)
        assert _toasts(query) == [texts.SESSION_BUTTON_STALE]
        assert bot.calls == []
        assert store.get_ask_session(now, IDLE) == before
        assert store.settings_with_prefix(PROMPT_PREFIX) == []
    finally:
        store.close()


@pytest.mark.parametrize("kind", ["c", "b", "r", "s"])
def test_button_after_session_ended_is_stale(kind):
    store, session, now = _store_with_session("personal")
    try:
        sid = session.session_id[:8]
        store.end_ask_session()
        bot = FakeBot()
        data = f"aq:s:{sid}:_" if kind == "s" else f"aq:{kind}:{sid}"
        query = _tap(_ctx(store, bot, _reader()), data)
        assert _toasts(query) == [texts.SESSION_BUTTON_STALE]
        assert bot.calls == []
    finally:
        store.close()


# --- real application: the Lanjut prompt end to end ----------------------------------------


@pytest.fixture
def h(tmp_path, monkeypatch):
    ask_ui.register_ask_prompts()  # other test files clear the prompt registry
    harness = Harness(tmp_path, monkeypatch)
    harness.app.add_handler(CallbackQueryHandler(session_callback, pattern=AQ_PATTERN))
    try:
        yield harness
    finally:
        harness.close()


def _session(h):
    return h.store.get_ask_session(datetime.now(LOCAL_TZ), h.settings.followup_idle_minutes)


def _prompt_id(h):
    keys = [k for k, _ in h.store.settings_with_prefix(PROMPT_PREFIX)]
    assert len(keys) == 1
    return int(keys[0][len(PROMPT_PREFIX):])


def test_lanjut_prompt_reply_is_answered_as_followup(h):
    h.open_session()
    sid = _session(h).session_id[:8]
    h.tap(f"aq:c:{sid}", mid=ANSWER_ID)
    sends = [d for e, d in h.api if e == "sendMessage"]
    assert len(sends) == 1
    assert "force_reply" in str(sends[0]["reply_markup"])
    prompt_id = _prompt_id(h)
    out = h.send("kalau yang itu?", 50, reply_to=prompt_id)
    assert h.router.calls == ["rewrite", "answer"]
    assert any(FOLLOWUP_ANSWER in t for t in out)
    assert h.captured(50) is None and h.notes() == []
    turns = h.store.get_turns(_session(h).session_id)
    assert [t.question for t in turns] == ["Apa itu ERD?", "kalau yang itu?"]
    # the prompt key is consumed
    assert h.store.settings_with_prefix(PROMPT_PREFIX) == []
    # the new last answer carries the new keyboard
    attached = [d for e, d in h.api if e == "editMessageReplyMarkup" and d.get("reply_markup")]
    assert attached == []  # the follow-up answer carries its keyboard in sendMessage itself
    sends = [d for e, d in h.api if e == "sendMessage" and d.get("reply_markup")]
    assert "aq:c:" in str(sends[-1]["reply_markup"])


def test_lanjut_prompt_reply_after_session_ended_says_so(h):
    from app import texts as t

    h.open_session()
    sid = _session(h).session_id[:8]
    h.tap(f"aq:c:{sid}", mid=ANSWER_ID)
    prompt_id = _prompt_id(h)
    h.store.end_ask_session()
    out = h.send("kalau yang itu?", 51, reply_to=prompt_id)
    assert out == [t.FOLLOWUP_ENDED]
    assert h.router.calls == []
    assert h.captured(51) is None and h.notes() == []


def test_lanjut_prompt_reply_for_a_replaced_session_says_so(h):
    from app import texts as t

    h.open_session()
    sid = _session(h).session_id[:8]
    h.tap(f"aq:c:{sid}", mid=ANSWER_ID)
    prompt_id = _prompt_id(h)
    h.store.end_ask_session()
    h.open_session()  # a different session now
    out = h.send("kalau yang itu?", 52, reply_to=prompt_id)
    assert out == [t.FOLLOWUP_ENDED]
    assert h.router.calls == []
    assert len(h.store.get_turns(_session(h).session_id)) == 1


def test_prompt_handler_is_registered_for_followup_kind():
    from app.ui import prompts

    prompts._HANDLERS.pop("followup", None)
    ask_ui.register_ask_prompts()
    assert prompts._HANDLERS["followup"] is ask_ui.followup_prompt_handler
    assert ui_input_handler is prompts.ui_input_handler
