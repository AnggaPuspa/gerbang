"""Example tests for message routing and the natural /ask flow.

Real application, real ``dispatch`` handler, real ``telegram.Update`` objects.
Only the HTTP layer of ``telegram.Bot`` is replaced (see ``Harness``).

Requirements 20.2, 20.3, 20.4, 20.5, 21.2, 22.1, 24.1, 24.2, 24.3, 25.1, 33.2.
"""
from __future__ import annotations

import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from telegram.ext import CallbackQueryHandler

from app import texts
from app.memory.session_ui import AQ_PATTERN, session_callback
from app.store import LOCAL_TZ
from tests.test_routing_followup import (
    ANSWER_ID,
    CHAT_ID,
    FOLLOWUP_ANSWER,
    UNRELATED_ID,
    USER_ID,
    Harness,
    RecordingRouter,
)

HINT_MARK = "pertanyaan lanjutan langsung"
ASK_ANSWER = "JAWABAN-ASK-OK"


class AskRouter(RecordingRouter):
    """Answers /ask with a short or a very long text."""

    def __init__(self, long: bool = False):
        super().__init__()
        self.long = long

    async def chat(self, messages, **kw):
        if messages[0]["content"] == texts.ASK_SYSTEM_PROMPT:
            self.calls.append("ask")
            body = (
                "\n".join(f"Baris penjelasan nomor {i} tentang ERD." for i in range(400))
                if self.long
                else ASK_ANSWER
            )
            return SimpleNamespace(text=body)
        return await super().chat(messages, **kw)


@pytest.fixture
def h(tmp_path, monkeypatch):
    harness = Harness(tmp_path, monkeypatch)
    harness.router = AskRouter()
    harness.app.bot_data["router"] = harness.router
    harness.app.add_handler(CallbackQueryHandler(session_callback, pattern=AQ_PATTERN))
    try:
        yield harness
    finally:
        harness.close()


def _session(h):
    return h.store.get_ask_session(datetime.now(LOCAL_TZ), h.settings.followup_idle_minutes)


def _turns(h):
    session = _session(h)
    return [] if session is None else h.store.get_turns(session.session_id)


def _send_raw(h, mid, **fields):
    """Deliver a non-text message (voice, photo, forward...) from the allowed user."""
    h.api.clear()
    payload = {
        "message_id": mid,
        "date": int(time.time()),
        "chat": {"id": CHAT_ID, "type": "private"},
        "from": {"id": USER_ID, "is_bot": False, "first_name": "T"},
        **fields,
    }
    h._deliver({"update_id": next(h._update_ids), "message": payload})
    return h.sent_texts()


def _hint_count(out):
    return sum(t.count(HINT_MARK) for t in out)


# --- Requirement 20: collisions ---


def test_plain_text_without_session_is_a_note(h):  # 20.2
    out = h.send("catatan biasa tanpa sesi", 1)
    assert h.captured(1) is not None
    assert h.router.calls == []
    assert any("Tersimpan" in t for t in out)


def test_plain_text_with_session_is_a_followup(h):  # 20.1 rule 5, 22.1
    h.open_session()
    out = h.send("kalau yang itu?", 2)
    assert h.router.calls == ["rewrite", "answer"]
    assert any(FOLLOWUP_ANSWER in t for t in out)
    assert h.captured(2) is None and h.notes() == []
    assert [t.question for t in _turns(h)] == ["Apa itu ERD?", "kalau yang itu?"]


def test_command_with_session_is_never_a_followup(h):  # 20.1 rule 1
    h.open_session()
    h.send("/last", 3)
    assert h.router.calls == [] and len(_turns(h)) == 1


def test_voice_with_session_goes_to_capture(h):  # 20.3
    h.open_session()
    _send_raw(h, 4, voice={"file_id": "f", "file_unique_id": "u", "duration": 3})
    assert h.router.calls == []
    assert len(_turns(h)) == 1


def test_photo_with_caption_with_session_goes_to_capture(h):  # 20.3, 20.4
    h.open_session()
    _send_raw(
        h,
        5,
        photo=[{"file_id": "p", "file_unique_id": "pu", "width": 10, "height": 10}],
        caption="Apa ini?",
    )
    assert h.router.calls == []
    assert len(_turns(h)) == 1


def test_forwarded_text_with_session_is_a_note(h):  # 20.3
    h.open_session()
    _send_raw(
        h,
        6,
        text="teruskan ini",
        forward_origin={"type": "hidden_user", "date": int(time.time()), "sender_user_name": "X"},
    )
    assert h.router.calls == []
    assert h.captured(6) is not None
    assert len(_turns(h)) == 1


def test_url_only_with_session_goes_to_capture(h):  # 20.3
    h.open_session()
    h.send("https://example.com/artikel", 7)
    assert h.router.calls == []
    assert len(_turns(h)) == 1


def test_reply_to_other_bot_message_with_session_is_a_note(h):  # 20.5
    h.open_session()
    h.send("catatan balasan", 8, reply_to=UNRELATED_ID)
    assert h.captured(8) is not None
    assert h.router.calls == []
    assert len(_turns(h)) == 1


def test_reply_to_quiz_wins_over_session(h):  # 20.1 rule 2
    h.open_session()
    h.set_quiz()
    h.send("Kunci utama", 9, reply_to=700)
    assert h.router.calls == ["grade"]
    assert len(_turns(h)) == 1


# --- Requirement 21.2: first-answer hint ---


def test_hint_only_in_first_answer(h):
    first = h.send("/ask apa itu ERD", 10)
    assert any(ASK_ANSWER in t for t in first)
    assert _hint_count(first) == 1
    follow = h.send("terus bedanya apa?", 11)
    assert any(FOLLOWUP_ANSWER in t for t in follow)
    assert _hint_count(follow) == 0
    follow = h.send("dan satu lagi", 12, reply_to=h.store.last_answer_message_id(_session(h).session_id))
    assert _hint_count(follow) == 0


# --- Requirements 24.1, 24.2: buttons on the last chunk only ---


def test_buttons_only_on_last_chunk_of_long_answer(h):
    h.router.long = True
    h.send("/ask jelaskan ERD", 20)
    sends = [d for e, d in h.api if e == "sendMessage"]
    assert len(sends) >= 2
    assert all(not d.get("reply_markup") for d in sends)
    edits = [d for e, d in h.api if e == "editMessageReplyMarkup" and d.get("reply_markup")]
    assert len(edits) == 1
    last_id = h.store.last_answer_message_id(_session(h).session_id)
    assert int(edits[0]["message_id"]) == last_id
    keyboard = repr(edits[0]["reply_markup"])
    for action in ("aq:c:", "aq:b:", "aq:n:", "aq:e:"):
        assert action in keyboard


def test_new_answer_removes_buttons_of_previous_answer(h):
    h.send("/ask jelaskan ERD", 21)
    first_last = h.store.last_answer_message_id(_session(h).session_id)
    h.send("lanjut dong", 22)
    stripped = [
        int(d["message_id"])
        for e, d in h.api
        if e == "editMessageReplyMarkup" and not d.get("reply_markup")
    ]
    assert first_last in stripped


# --- Requirement 25.1: silent /selesai ---


def test_selesai_is_silent_and_ends_session(h):
    h.send("/ask apa itu ERD", 30)
    assert _session(h) is not None
    last_id = h.store.last_answer_message_id(_session(h).session_id)
    out = h.send("/selesai", 31)
    assert out == [texts.FOLLOWUP_CLOSED]
    sent = [d for e, d in h.api if e == "sendMessage"]
    assert sent and all(d.get("disable_notification") for d in sent)
    assert any(
        e == "editMessageReplyMarkup" and int(d["message_id"]) == last_id and not d.get("reply_markup")
        for e, d in h.api
    )
    assert _session(h) is None
    # Plain text after the session ended is a note again (20.2).
    h.send("catatan setelah selesai", 32)
    assert h.captured(32) is not None


# --- Requirement 24.3: Simpan sebagai Catatan ---


def test_save_as_note_keeps_last_active_at(h):
    h.send("/ask apa itu ERD", 40)
    session = _session(h)
    before = session.last_active_at
    last_id = h.store.last_answer_message_id(session.session_id)
    sid8 = session.session_id[:8]

    h.tap(f"aq:n:{sid8}", mid=last_id)
    assert h.captured(40) is not None
    assert len(h.notes()) == 1
    assert _session(h).last_active_at == before
    assert len(_turns(h)) == 1

    # A second tap saves nothing more and says so.
    h.tap(f"aq:n:{sid8}", mid=last_id)
    answers = [d for e, d in h.api if e == "answerCallbackQuery"]
    assert any(texts.SESSION_SAVE_ALREADY in str(d.get("text", "")) for d in answers)
    assert len(h.notes()) == 1
    assert _session(h).last_active_at == before
