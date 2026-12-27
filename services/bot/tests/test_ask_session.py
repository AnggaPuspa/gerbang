"""Tests for the /ask refactor: session opening and prompt isolation.

Requirements 1.1-1.5, 5.3.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

from app import texts
from app.ai.openrouter import AIUnavailable
from app.memory import ask
from app.memory.history import AnswerState
from app.memory.hindsight import Fact, HindsightError
from app.store import LOCAL_TZ, Store
from tests.test_ask import FakeReader, FakeRouter

IDLE = 30


class _Msg:
    def __init__(self, text, first_id=100):
        self.text = text
        self.next_id = first_id
        self.sent = []

    async def reply_text(self, text, **kwargs):
        self.sent.append(text)
        mid = self.next_id
        self.next_id += 1
        return SimpleNamespace(message_id=mid)


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "bot.db"))
    yield s
    s.close()


def _ask(store, text, reader, router, first_id=100, with_store=True):
    msg = _Msg(text, first_id)
    bot_data = {
        "hindsight": reader,
        "router": router,
        "settings": SimpleNamespace(followup_max_turns=5),
    }
    if with_store:
        bot_data["store"] = store
    ctx = SimpleNamespace(application=SimpleNamespace(bot_data=bot_data))
    asyncio.run(ask.ask_command(SimpleNamespace(effective_message=msg), ctx))
    return msg


def _good_reader():
    return FakeReader(discovered=("personal",), data={"personal": [Fact("1", "Nama saya Budi")]})


def _session(store):
    return store.get_ask_session(datetime.now(LOCAL_TZ), IDLE)


def test_success_opens_session_with_ids(store):
    msg = _ask(store, "/ask siapa saya", _good_reader(), FakeRouter("Kamu Budi."), 100)
    s = _session(store)
    assert s is not None and s.bank_id is None
    turns = store.get_turns(s.session_id)
    assert len(turns) == 1
    assert turns[0].question == "siapa saya"
    assert turns[0].answer == "Kamu Budi."
    now = datetime.now(LOCAL_TZ)
    for i in range(len(msg.sent)):
        assert store.answer_message_state(100 + i, now, IDLE) is AnswerState.ACTIVE
    assert store.answer_message_state(999, now, IDLE) is AnswerState.UNKNOWN


def test_multi_chunk_answer_records_every_id(store):
    long_answer = "\n".join(f"baris {i} " + "x" * 80 for i in range(120))
    msg = _ask(store, "/ask apa?", _good_reader(), FakeRouter(long_answer), 200)
    assert len(msg.sent) > 1
    now = datetime.now(LOCAL_TZ)
    for i in range(len(msg.sent)):
        assert store.answer_message_state(200 + i, now, IDLE) is AnswerState.ACTIVE


def test_explicit_bank_stored(store):
    reader = FakeReader(discovered=("personal", "app-alpha"), data={"app-alpha": [Fact("1", "x")]})
    _ask(store, "/ask @app-alpha apa?", reader, FakeRouter())
    assert _session(store).bank_id == "app-alpha"


@pytest.mark.parametrize(
    "text,reader,router",
    [
        ("/ask", _good_reader(), FakeRouter()),
        ("/ask #secret apa?", FakeReader(allowed=("notes",), auto=False), FakeRouter()),
        ("/ask apa?", FakeReader(discovered=("personal",)), FakeRouter()),
        ("/ask apa?", FakeReader(discovered=("personal",), error=HindsightError("down")), FakeRouter()),
        ("/ask apa?", _good_reader(), FakeRouter(error=AIUnavailable("x"))),
    ],
    ids=["usage", "bank_not_allowed", "no_results", "hindsight_down", "ai_down"],
)
def test_notice_outcomes_leave_session_untouched(store, text, reader, router):
    _ask(store, "/ask lama", _good_reader(), FakeRouter("Jawaban lama."), 10)
    before = _session(store)
    msg = _ask(store, text, reader, router, 500)
    assert msg.sent  # a notice was sent
    after = _session(store)
    assert after == before
    turns = store.get_turns(after.session_id)
    assert [t.answer for t in turns] == ["Jawaban lama."]
    assert store.answer_message_state(500, datetime.now(LOCAL_TZ), IDLE) is AnswerState.UNKNOWN


def test_notice_without_session_opens_none(store):
    _ask(store, "/ask apa?", FakeReader(discovered=("personal",)), FakeRouter())
    assert _session(store) is None


def test_new_answer_replaces_old_session(store):
    _ask(store, "/ask satu", _good_reader(), FakeRouter("Jawaban satu."), 10)
    old = _session(store)
    _ask(store, "/ask dua", _good_reader(), FakeRouter("Jawaban dua."), 20)
    new = _session(store)
    assert new.session_id != old.session_id
    assert store.get_turns(old.session_id) == []
    assert [t.answer for t in store.get_turns(new.session_id)] == ["Jawaban dua."]
    now = datetime.now(LOCAL_TZ)
    assert store.answer_message_state(10, now, IDLE) is AnswerState.ENDED
    assert store.answer_message_state(20, now, IDLE) is AnswerState.ACTIVE


def test_ask_still_works_without_store(store):
    msg = _ask(store, "/ask siapa saya", _good_reader(), FakeRouter("Halo."), with_store=False)
    assert msg.sent
    assert _session(store) is None


def test_ask_prompt_contains_no_stored_turn(store):
    _ask(store, "/ask satu", _good_reader(), FakeRouter("RAHASIA-JAWABAN-LAMA"), 10)
    router = FakeRouter("Jawaban baru.")
    _ask(store, "/ask dua", _good_reader(), router, 20)
    assert [m["role"] for m in router.messages] == ["system", "user"]
    assert router.messages[0]["content"] == texts.ASK_SYSTEM_PROMPT
    joined = " ".join(m["content"] for m in router.messages)
    assert "RAHASIA-JAWABAN-LAMA" not in joined
    assert "satu" not in router.messages[1]["content"].split("Fakta:")[0]


def test_run_ask_result_fields():
    res = asyncio.run(
        ask.run_ask("/ask @app-alpha apa?", FakeReader(discovered=("app-alpha",), data={"app-alpha": [Fact("1", "x")]}), FakeRouter("Oke."))
    )
    assert res.ok and res.bank == "app-alpha" and res.question == "apa?"
    assert res.answer_markdown == "Oke."
    notice = asyncio.run(ask.run_ask("/ask", FakeReader(), FakeRouter()))
    assert not notice.ok and notice.reply == texts.ASK_USAGE and notice.answer_markdown == ""
