"""Unit tests for the follow-up flow (app/memory/followup.py).

Requirements 1.5, 2.3, 3.1, 3.3, 3.4, 3.7, 3.8, 4.8, 5.1, 5.2, 6.2, 6.5.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime
from types import SimpleNamespace

import pytest
from telegram import Update

from app import main, texts
from app.ai.openrouter import AIUnavailable
from app.memory import followup
from app.memory.hindsight import Fact, HindsightError
from app.store import LOCAL_TZ, Store, to_local_iso
from tests.test_ask import FakeReader

IDLE = 30
MAX_TURNS = 5
SECRET_Q = "RAHASIA-PERTANYAAN-XYZ"
SECRET_A = "RAHASIA-JAWABAN-XYZ"


class ScriptedRouter:
    """Answers rewrite calls and answer calls separately; records every call."""

    def __init__(self, rewrite="kueri mandiri", answer="Jawaban baru.", rewrite_error=None, answer_error=None):
        self.rewrite = rewrite
        self.answer = answer
        self.rewrite_error = rewrite_error
        self.answer_error = answer_error
        self.rewrite_calls = []
        self.answer_calls = []

    async def chat(self, messages, **kw):
        if messages[0]["content"] == texts.REWRITE_SYSTEM_PROMPT:
            self.rewrite_calls.append((messages, kw))
            if self.rewrite_error:
                raise self.rewrite_error
            return SimpleNamespace(text=self.rewrite)
        self.answer_calls.append(messages)
        if self.answer_error:
            raise self.answer_error
        return SimpleNamespace(text=self.answer)

    @property
    def total_calls(self):
        return len(self.rewrite_calls) + len(self.answer_calls)


class FakeMessage:
    def __init__(self, text, reply_to=None, first_id=300):
        self.text = text
        self.reply_to_message = SimpleNamespace(message_id=reply_to) if reply_to is not None else None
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


def _now_iso():
    return to_local_iso(datetime.now(LOCAL_TZ))


def _open(store, bank=None, question="Apa itu ERD?", answer="ERD adalah diagram.", ids=(100,)):
    return store.open_ask_session(bank, question, answer, list(ids), _now_iso(), MAX_TURNS)


def _reader(bank="personal", text="Fakta tentang ERD"):
    return FakeReader(discovered=(bank,), data={bank: [Fact("1", text)]})


def _ctx(store, reader, router):
    settings = SimpleNamespace(followup_max_turns=MAX_TURNS, followup_idle_minutes=IDLE)
    bot_data = {"store": store, "settings": settings, "router": router, "hindsight": reader}
    return SimpleNamespace(application=SimpleNamespace(bot_data=bot_data))


def _reply(store, text, reader, router, reply_to=100):
    msg = FakeMessage(text, reply_to=reply_to)
    ctx = _ctx(store, reader, router)
    asyncio.run(followup.followup_handler(SimpleNamespace(effective_message=msg), ctx))
    return msg


def _session(store):
    return store.get_ask_session(datetime.now(LOCAL_TZ), IDLE)


def _snapshot(store):
    s = _session(store)
    return s, [(t.seq, t.question, t.answer) for t in store.get_turns(s.session_id)]


# --- happy path ---

def test_rewrite_output_used_for_recall_and_window_reaches_answer(store):
    _open(store)
    reader = _reader()
    router = ScriptedRouter(rewrite="apa itu primary key di ERD")
    msg = _reply(store, "kalau yang itu?", reader, router)
    assert reader.calls == [("personal", "apa itu primary key di ERD")]
    assert len(router.rewrite_calls) == 1
    _, kw = router.rewrite_calls[0]
    assert kw["temperature"] == 0 and kw["max_tokens"] == 120
    # The window reaches the answer call as alternating user/assistant messages.
    roles = [m["role"] for m in router.answer_calls[0]]
    assert roles == ["system", "user", "assistant", "user"]
    assert router.answer_calls[0][1]["content"] == "Apa itu ERD?"
    assert router.answer_calls[0][2]["content"] == "ERD adalah diagram."
    assert "kalau yang itu?" in router.answer_calls[0][3]["content"]
    assert msg.sent


def test_fixed_bank_stays_fixed(store):
    _open(store, bank="app-alpha")
    reader = FakeReader(
        discovered=("personal", "app-alpha", "courses"),
        data={"app-alpha": [Fact("1", "x")], "personal": [Fact("2", "y")]},
    )
    _reply(store, "lanjut dong", reader, ScriptedRouter())
    assert [b for b, _ in reader.calls] == ["app-alpha"]


def test_new_turn_stored_and_extends_window(store):
    session = _open(store, ids=(100,))
    router = ScriptedRouter(answer="Jawaban kedua.")
    msg = _reply(store, "lanjutkan", _reader(), router)
    turns = store.get_turns(session.session_id)
    assert [t.question for t in turns] == ["Apa itu ERD?", "lanjutkan"]
    assert turns[1].answer == "Jawaban kedua."
    now = datetime.now(LOCAL_TZ)
    assert store.answer_message_state(300, now, IDLE).name == "ACTIVE"
    assert len(msg.sent) >= 1
    # The next reply sees both turns in the window.
    router2 = ScriptedRouter()
    _reply(store, "dan lagi?", _reader(), router2, reply_to=300)
    roles = [m["role"] for m in router2.answer_calls[0]]
    assert roles == ["system", "user", "assistant", "user", "assistant", "user"]


# --- ended / unknown ---

def test_reply_to_ended_answer_sends_notice_no_router_no_capture(store):
    _open(store, ids=(100,))
    store.end_ask_session()
    router = ScriptedRouter()
    reader = _reader()
    msg = _reply(store, "masih ada?", reader, router)
    assert msg.sent == [texts.FOLLOWUP_ENDED]
    assert router.total_calls == 0
    assert reader.calls == []
    assert store.latest_capture() is None


# --- failures keep the session ---

@pytest.mark.parametrize(
    "reader,router,notice",
    [
        (FakeReader(discovered=("personal",)), ScriptedRouter(), texts.ASK_NO_RESULTS_BANKS.format(banks="personal")),
        (
            FakeReader(discovered=("personal",), error=HindsightError("down")),
            ScriptedRouter(),
            texts.ASK_HINDSIGHT_DOWN,
        ),
        (_reader(), ScriptedRouter(answer_error=AIUnavailable("x")), texts.ASK_AI_UNAVAILABLE),
    ],
    ids=["no_facts", "hindsight_down", "ai_down"],
)
def test_failures_leave_session_unchanged(store, reader, router, notice):
    _open(store)
    before = _snapshot(store)
    msg = _reply(store, "lanjut", reader, router)
    assert msg.sent == [notice]
    assert _snapshot(store) == before
    assert store.answer_message_state(300, datetime.now(LOCAL_TZ), IDLE).name == "UNKNOWN"


def test_failed_rewrite_falls_back_to_raw_message(store):
    _open(store)
    reader = _reader()
    router = ScriptedRouter(rewrite_error=AIUnavailable("x"))
    msg = _reply(store, "pesan mentah", reader, router)
    assert reader.calls == [("personal", "pesan mentah")]
    assert msg.sent
    assert len(store.get_turns(_session(store).session_id)) == 2


def test_empty_rewrite_falls_back_to_raw_message(store):
    _open(store)
    reader = _reader()
    _reply(store, "pesan mentah", reader, ScriptedRouter(rewrite="   "))
    assert reader.calls[0][1] == "pesan mentah"


# --- /selesai ---

def _selesai(store):
    msg = FakeMessage("/selesai")
    asyncio.run(
        followup.selesai_command(
            SimpleNamespace(effective_message=msg), _ctx(store, _reader(), ScriptedRouter())
        )
    )
    return msg


def test_selesai_with_session(store):
    _open(store)
    assert _selesai(store).sent == [texts.FOLLOWUP_CLOSED]
    assert _session(store) is None


def test_selesai_without_session(store):
    assert _selesai(store).sent == [texts.FOLLOWUP_NONE]


# --- privacy: logs, files, captures ---

def test_logs_contain_no_question_or_answer_text(store, caplog):
    caplog.set_level(logging.DEBUG)
    _open(store, question=SECRET_Q, answer=SECRET_A)
    _reply(store, SECRET_Q + " lagi", _reader(text=SECRET_A), ScriptedRouter(answer=SECRET_A))
    _reply(store, SECRET_Q, _reader(), ScriptedRouter(rewrite_error=AIUnavailable("x")))
    _reply(store, SECRET_Q, _reader(), ScriptedRouter(answer_error=AIUnavailable("x")))
    _reply(store, SECRET_Q, FakeReader(discovered=("personal",), error=HindsightError("down")), ScriptedRouter())
    assert "RAHASIA" not in caplog.text


def test_no_file_or_capture_row_created(store, tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    _open(store)
    before = set(os.listdir(tmp_path))
    _reply(store, "lanjut", _reader(), ScriptedRouter())
    store.end_ask_session()
    _reply(store, "lagi", _reader(), ScriptedRouter())
    assert os.listdir(work) == []
    assert set(os.listdir(tmp_path)) == before
    assert store.latest_capture() is None
    rows = store._conn.execute("SELECT COUNT(*) FROM captured_messages").fetchone()[0]
    assert rows == 0


# --- unexpected error goes through the global error handler ---

def test_unexpected_error_replies_internal_error_and_keeps_session(store):
    _open(store)
    before = _snapshot(store)

    class Boom(ScriptedRouter):
        async def chat(self, messages, **kw):
            if messages[0]["content"] == texts.REWRITE_SYSTEM_PROMPT:
                return SimpleNamespace(text="kueri")
            raise RuntimeError("boom")

    msg = FakeMessage("lanjut", reply_to=100)
    class _Upd(Update):
        @property
        def effective_message(self):
            return msg

    update = _Upd(update_id=1)
    ctx = _ctx(store, _reader(), Boom())
    err = None
    try:
        asyncio.run(followup.followup_handler(update, ctx))
    except Exception as exc:  # what PTB would pass to the error handler
        err = exc
    assert isinstance(err, RuntimeError)
    ctx.error = err
    asyncio.run(main.error_handler(update, ctx))
    assert msg.sent == [texts.INTERNAL_ERROR]
    assert _snapshot(store) == before
