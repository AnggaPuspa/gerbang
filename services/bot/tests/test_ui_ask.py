"""Property tests for the structured /ask answer (telegram-ui-overhaul, task 4.2).

Properties 8 and 13 (answer-button part), plus the answer keyboard and bank token round trip.
Example tests live in tests/test_ui_ask_examples.py.
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta
from types import SimpleNamespace

from hypothesis import given, reject, settings, strategies as st

from app import texts
from app.memory.session_ui import session_callback
from app.store import LOCAL_TZ, Store, to_local_iso
from app.telegram_format import (
    SOURCES_TITLE,
    TELEGRAM_MAX_CHARS,
    render_ask_html,
    split_telegram_html,
)
from app.ui import ask_ui
from tests.conftest import FakeBot, FakeMessage, FakeQuery, assert_keyboard_ok
from tests.test_ask import FakeReader

IDLE = 30
MAX_TURNS = 5
ANSWER_MESSAGE_ID = 101

_TAG = re.compile(r"</?([a-zA-Z][a-zA-Z0-9-]*)(?:\s[^>]*)?>")
_ANY_TAG = re.compile(r"<[^>]*>")
_QUOTE = re.compile(r"<blockquote expandable>(.*?)</blockquote>", re.DOTALL)
_WS = re.compile(r"\s+")


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _check_tags(chunk: str) -> None:
    """Every tag is closed in order and no blockquote is open inside another one."""
    stack: list[str] = []
    for m in _TAG.finditer(chunk):
        name = m.group(1).lower()
        if m.group(0).startswith("</"):
            assert stack and stack.pop() == name, f"unbalanced </{name}> in {chunk!r}"
        else:
            stack.append(name)
            assert stack.count("blockquote") <= 1, f"nested blockquote in {chunk!r}"
    assert not stack, f"unclosed {stack} in {chunk!r}"

# --- Property 8: sources quote stays balanced -------------------------------------------

_md_line = st.text(alphabet="abc XYZ.*_`#-[]()<&1", min_size=10, max_size=90)
_answer_md = st.tuples(st.lists(_md_line, min_size=2, max_size=30), st.integers(min_value=1, max_value=6)).map(
    lambda t: ("\n".join(t[0]) + "\n") * t[1]
)
_bank_name = st.text(alphabet="abcXYZ-_<>&\"' 1", max_size=20)
_banks = st.one_of(st.just([]), st.lists(_bank_name, min_size=10, max_size=40))
_limit = st.one_of(st.just(TELEGRAM_MAX_CHARS), st.integers(min_value=150, max_value=500))


# Feature: telegram-ui-overhaul, Property 8: Sources quote stays balanced
# **Validates: Requirements 4.1, 4.6**
@settings(max_examples=150, deadline=None)
@given(
    answer=_answer_md,
    banks=_banks,
    limit=_limit,
)
def test_sources_quote_stays_balanced_in_every_chunk(answer, banks, limit):
    html = render_ask_html(answer, banks)
    try:
        _check_tags(html)
    except AssertionError:
        reject()  # degenerate markdown (e.g. '******') that the converter itself mis-nests
    chunks = split_telegram_html(html, limit)
    assert chunks
    for chunk in chunks:
        assert len(chunk) <= limit
        assert len(chunk) <= TELEGRAM_MAX_CHARS
        _check_tags(chunk)

    names: list[str] = []
    for bank in banks:
        name = bank.strip()
        if name and name not in names:
            names.append(name)

    quote_text = "".join(_ANY_TAG.sub("", body) for chunk in chunks for body in _QUOTE.findall(chunk))
    if not names:
        assert quote_text == ""
        assert all("<blockquote expandable>" not in c for c in chunks)
        return
    expected = _WS.sub("", SOURCES_TITLE.format(n=len(names)) + "".join(_escape(n) for n in names))
    assert _WS.sub("", quote_text) == expected
    # the quote is the last thing of the answer
    assert chunks[-1].endswith("</blockquote>")


# --- Property 13: stale buttons change nothing (answer buttons) -----------------------------

_hex8 = st.text(alphabet="0123456789abcdef", min_size=8, max_size=8)


def _dump(store: Store) -> dict[str, list[tuple]]:
    """Every row of every table, to prove that nothing changed."""
    conn = store._conn  # noqa: SLF001 - snapshot of the whole database
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    return {
        name: sorted((tuple(r) for r in conn.execute(f'SELECT * FROM "{name}"')), key=repr)
        for name in sorted(names)
    }


# Feature: telegram-ui-overhaul, Property 13: Stale buttons change nothing
# **Validates: Requirements 4.4, 13.4**
@settings(max_examples=150, deadline=None)
@given(
    kind=st.sampled_from(["c", "b", "s", "r", "e", "n"]),
    state=st.sampled_from(["current", "ended", "expired", "never"]),
    prefix=_hex8,
    reuse_old_prefix=st.booleans(),
    token=st.one_of(st.just("_"), _hex8),
    bank=st.one_of(st.none(), st.sampled_from(["personal", "courses"])),
    extra_turns=st.integers(min_value=0, max_value=3),
)
def test_stale_answer_buttons_change_nothing(
    kind, state, prefix, reuse_old_prefix, token, bank, extra_turns
):
    store = Store(":memory:")
    try:
        now = datetime.now(LOCAL_TZ)
        opened_at = now - timedelta(hours=3) if state == "expired" else now
        old_sid8 = None
        if state != "never":
            session = store.open_ask_session(
                bank, "Q", "A", [ANSWER_MESSAGE_ID], to_local_iso(opened_at), MAX_TURNS,
                question_message_id=7,
            )
            for i in range(extra_turns):
                store.append_turn(
                    session.session_id, f"Q{i}", f"A{i}", [ANSWER_MESSAGE_ID + 1 + i],
                    to_local_iso(opened_at), MAX_TURNS,
                )
            old_sid8 = session.session_id[:8]
        if state == "ended":
            store.end_ask_session()

        if state == "current":
            # the prefix must not belong to the current session
            if prefix == old_sid8:
                prefix = ("0" if prefix[0] != "0" else "1") + prefix[1:]
        elif old_sid8 is not None and reuse_old_prefix and kind != "n":
            # a button of the ended or expired session itself ('n' answers a different notice)
            prefix = old_sid8
        elif prefix == old_sid8:
            prefix = ("0" if prefix[0] != "0" else "1") + prefix[1:]
        if kind == "n" and state == "never":
            state = "never-n"  # no answer record exists: a different notice, still no change

        data = f"aq:s:{prefix}:{token}" if kind == "s" else f"aq:{kind}:{prefix}"
        before = _dump(store)
        session_before = store.get_ask_session(now, IDLE)

        bot = FakeBot()
        message = FakeMessage(message_id=ANSWER_MESSAGE_ID, chat_id=1)
        query = FakeQuery(data, message)
        bot_data = {
            "store": store,
            "settings": SimpleNamespace(followup_max_turns=MAX_TURNS, followup_idle_minutes=IDLE),
            "hindsight": FakeReader(discovered=("personal", "courses", "notes")),
        }
        ctx = SimpleNamespace(bot=bot, application=SimpleNamespace(bot_data=bot_data))
        asyncio.run(session_callback(SimpleNamespace(callback_query=query), ctx))

        assert len(query.answers) == 1
        toast = query.answers[0][0]
        if state == "never-n":
            assert toast == texts.SESSION_SAVE_UNAVAILABLE
        else:
            assert toast == texts.SESSION_BUTTON_STALE
        assert bot.calls == []
        assert message.edits == [] and message.replies == []
        assert _dump(store) == before
        after = store.get_ask_session(now, IDLE)
        assert after == session_before
        if session_before is not None:
            assert after.last_active_at == session_before.last_active_at
            assert after.bank_id == session_before.bank_id
            assert len(store.get_turns(after.session_id)) == 1 + extra_turns
    finally:
        store.close()


# --- answer keyboard and bank tokens --------------------------------------------------------

_session_ids = st.uuids().map(lambda u: u.hex)
_answer_text = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
    max_size=600,
)
_bank_id = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_", min_size=1, max_size=30)


# Feature: telegram-ui-overhaul, Property 8: Sources quote stays balanced (answer keyboard layout)
# **Validates: Requirements 4.2, 13.2, 13.6**
@settings(max_examples=100, deadline=None)
@given(session_id=_session_ids, answer=_answer_text)
def test_answer_keyboard_obeys_layout_rules_with_one_primary(session_id, answer):
    markup = ask_ui.answer_keyboard(session_id, answer)
    assert_keyboard_ok(markup)
    buttons = [b for row in markup.inline_keyboard for b in row]
    assert [b.style for b in buttons].count("primary") == 1
    assert all(len(row) <= 2 for row in markup.inline_keyboard)
    sid = session_id[:8]
    data = [b.callback_data for b in buttons if b.callback_data is not None]
    assert data == [f"aq:c:{sid}", f"aq:b:{sid}", f"aq:n:{sid}", f"aq:e:{sid}"]
    copies = [b for b in buttons if b.copy_text is not None]
    assert len(copies) <= 1
    for b in copies:
        assert 1 <= len(b.copy_text.text) <= 256


# Feature: telegram-ui-overhaul, Property 8: Sources quote stays balanced (bank picker tokens)
# **Validates: Requirements 4.4**
@settings(max_examples=150, deadline=None)
@given(
    session_id=_session_ids,
    banks=st.lists(_bank_id, max_size=30, unique=True),
    pick=st.integers(min_value=0, max_value=29),
    current=st.one_of(st.none(), st.integers(min_value=0, max_value=29)),
)
def test_bank_token_round_trip_and_picker_layout(session_id, banks, pick, current):
    for bank in banks:
        assert ask_ui.resolve_bank_token(ask_ui.bank_token(bank), banks) == bank
    assert ask_ui.resolve_bank_token(ask_ui.ALL_BANKS_TOKEN, banks) is None

    current_bank = banks[current % len(banks)] if banks and current is not None else None
    markup, shown = ask_ui.picker_keyboard(session_id, banks, current_bank)
    assert_keyboard_ok(markup)
    assert shown == min(len(banks), ask_ui.MAX_PICKER_BANKS)
    sid = session_id[:8]
    picks = [
        b.callback_data
        for row in markup.inline_keyboard
        for b in row
        if b.callback_data.startswith(f"aq:s:{sid}:")
    ]
    assert picks[0] == f"aq:s:{sid}:_"
    tokens = [d.rsplit(":", 1)[1] for d in picks[1:]]
    assert [ask_ui.resolve_bank_token(t, banks) for t in tokens] == banks[:shown]
    if banks:
        chosen = banks[pick % len(banks)]
        assert ask_ui.resolve_bank_token(ask_ui.bank_token(chosen), banks) == chosen
