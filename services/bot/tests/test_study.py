"""Unit tests for app/study/refresher.py. Validates: Requirements 9.3, 9.5-9.7"""
from __future__ import annotations

import asyncio
import json
import random
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app import texts
from app.ai.openrouter import AIUnavailable
from app.memory.hindsight import Fact
from app.store import LOCAL_TZ, Store, to_local_iso
from app.study import refresher

NOW = datetime(2025, 3, 10, 6, 0, tzinfo=LOCAL_TZ)

GOOD = json.dumps(
    {
        "concepts": [{"title": f"K{i}", "summary": f"S{i}"} for i in range(3)],
        "quiz": {"question": "Apa itu ERD?", "expected_answer": "Diagram entitas"},
    }
)


class FakeReader:
    def __init__(self, n=0, error=None):
        self.facts = [Fact(id=f"m{i}", text=f"fakta {i}", document_id=f"d{i}") for i in range(n)]
        self.error = error

    async def list_memories(self, bank, limit, offset):
        if self.error:
            raise self.error
        return self.facts[offset : offset + limit]


class FakeRouter:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = 0

    async def chat(self, messages, **kw):
        self.calls += 1
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return SimpleNamespace(text=r, model="m")


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append(text)
        return SimpleNamespace(message_id=100 + len(self.sent))


class FakeMessage:
    def __init__(self, text="", reply_to=None):
        self.text = text
        self.chat_id = 1
        self.reply_to_message = SimpleNamespace(message_id=reply_to) if reply_to else None
        self.replies = []

    async def reply_text(self, t, **kwargs):
        self.replies.append(t)


def ctx(store, router, args=None):
    app = SimpleNamespace(
        bot_data={refresher.BOT_DATA_STORE: store, refresher.BOT_DATA_ROUTER: router}
    )
    return SimpleNamespace(application=app, args=args)


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


def run(coro):
    return asyncio.run(coro)


def send(store, reader, router, **kw):
    bot = FakeBot()
    status = run(
        refresher.send_study(bot, 1, store, reader, router, now=NOW, rng=random.Random(1), **kw)
    )
    return status, bot


# --- rotation (9.3) ---

def test_select_excludes_recent_ids(store):
    reader = FakeReader(10)
    store.record_study_use("courses", ["m0", "m1", "m2", "m3"], to_local_iso(NOW))
    picked = run(refresher.select_concepts(reader, store, now=NOW, rng=random.Random(0)))
    assert len(picked) == 6
    assert not {f.id for f in picked} & {"m0", "m1", "m2", "m3"}


def test_select_ignores_old_history(store):
    reader = FakeReader(6)
    old = to_local_iso(NOW - timedelta(days=40))
    store.record_study_use("courses", [f"m{i}" for i in range(6)], old)
    picked = run(refresher.select_concepts(reader, store, now=NOW))
    assert len(picked) == 6


def test_select_resets_when_exhausted(store):
    reader = FakeReader(8)
    store.record_study_use("courses", [f"m{i}" for i in range(7)], to_local_iso(NOW))
    picked = run(refresher.select_concepts(reader, store, now=NOW))
    assert len(picked) == 6
    assert store.recent_study_ids("courses") == set()


def test_select_empty_bank(store):
    assert run(refresher.select_concepts(FakeReader(0), store, now=NOW)) == []


def test_select_small_pool_resets_and_returns_whole_pool(store):
    reader = FakeReader(2)
    store.record_study_use("courses", ["m0"], to_local_iso(NOW))
    picked = run(refresher.select_concepts(reader, store, now=NOW))
    assert {f.id for f in picked} == {"m0", "m1"}
    assert store.recent_study_ids("courses") == set()


def test_load_candidates_pages(store):
    assert len(run(refresher.load_candidates(FakeReader(250)))) == 250


# --- JSON parse + retry (9.5) ---

def test_parse_fenced_and_wrapped_json():
    m = refresher.parse_study_json(f"```json\n{GOOD}\n```", need_concepts=True)
    assert m and len(m.concepts) == 3 and m.quiz.expected_answer == "Diagram entitas"
    m = refresher.parse_study_json(f"Nih: {GOOD} ok", need_concepts=True)
    assert m is not None


@pytest.mark.parametrize("bad", ["bukan json", "[]", '{"quiz": {"question": "x"}}', '{"quiz": 1}'])
def test_parse_rejects_bad(bad):
    assert refresher.parse_study_json(bad, need_concepts=False) is None


def test_parse_requires_concepts_unless_quiz_only():
    only_quiz = json.dumps({"quiz": {"question": "q", "expected_answer": "a"}})
    assert refresher.parse_study_json(only_quiz, need_concepts=True) is None
    assert refresher.parse_study_json(only_quiz, need_concepts=False) is not None


def test_retry_once_on_parse_failure(store):
    router = FakeRouter("rusak", GOOD)
    status, bot = send(store, FakeReader(8), router)
    assert status == "sent" and router.calls == 2
    assert store.get_active_quiz() is not None


def test_two_parse_failures_fall_back_to_plain_refresher(store):
    router = FakeRouter("rusak", "rusak lagi")
    status, bot = send(store, FakeReader(8), router)
    assert status == "sent" and router.calls == 2
    assert store.get_active_quiz() is None
    assert "Kuis" not in bot.sent[0]


# --- send_study / active_quiz storage (9.5) ---

def test_refresher_stores_quiz_hides_answer_and_records_use(store):
    status, bot = send(store, FakeReader(8), FakeRouter(GOOD))
    assert status == "sent"
    assert "Diagram entitas" not in bot.sent[0]
    assert "Apa itu ERD?" in bot.sent[0]
    quiz = store.get_active_quiz()
    assert quiz.quiz_message_id == 101
    assert quiz.expected_answer == "Diagram entitas"
    assert quiz.answered_at is None
    assert quiz.sources and quiz.sources[0].startswith("courses · ")
    assert len(store.recent_study_ids("courses")) == 6


def test_quiz_only_sends_just_question(store):
    reply = json.dumps({"quiz": {"question": "Q?", "expected_answer": "A"}})
    status, bot = send(store, FakeReader(8), FakeRouter(reply), quiz_only=True)
    assert status == "sent"
    assert bot.sent[0].startswith("❓") and "Refresher" not in bot.sent[0]
    assert store.get_active_quiz().question == "Q?"


def test_new_quiz_replaces_answered_one(store):
    send(store, FakeReader(8), FakeRouter(GOOD))
    store.mark_quiz_answered(to_local_iso(NOW))
    send(store, FakeReader(8), FakeRouter(GOOD))
    q = store.get_active_quiz()
    assert q.answered_at is None and q.quiz_message_id == 101


def test_failure_statuses_send_nothing(store):
    s, bot = send(store, FakeReader(0), FakeRouter())
    assert s == "no_material" and bot.sent == []
    from app.memory.hindsight import HindsightError

    s, _ = send(store, FakeReader(3, error=HindsightError("x")), FakeRouter())
    assert s == "hindsight_error"
    s, bot = send(store, FakeReader(8), FakeRouter(AIUnavailable("x")))
    assert s == "ai_unavailable" and bot.sent == []
    assert store.recent_study_ids("courses") == set()


def test_scheduled_job_skips_on_unexpected_error(store):
    class Boom(FakeBot):
        async def send_message(self, chat_id, text, **kw):
            raise RuntimeError("telegram down")

    out = run(
        refresher.send_scheduled_refresher(
            Boom(), 1, store, FakeReader(8), FakeRouter(GOOD)
        )
    )
    assert out == "error"


# --- /jawab and grading (9.6, 9.7) ---

def test_jawab_without_quiz(store):
    msg = FakeMessage("/jawab x")
    run(refresher.jawab_command(SimpleNamespace(effective_message=msg), ctx(store, FakeRouter(), ["x"])))
    assert msg.replies == [texts.STUDY_NO_ACTIVE_QUIZ]


def test_jawab_empty_answer(store):
    send(store, FakeReader(8), FakeRouter(GOOD))
    msg = FakeMessage("/jawab")
    run(refresher.jawab_command(SimpleNamespace(effective_message=msg), ctx(store, FakeRouter(), [])))
    assert msg.replies == [texts.STUDY_ANSWER_EMPTY]


def test_jawab_grades_and_marks_answered(store):
    send(store, FakeReader(8), FakeRouter(GOOD))
    router = FakeRouter("✅ Benar. Mantap.")
    msg = FakeMessage("/jawab diagram entitas")
    run(refresher.jawab_command(SimpleNamespace(effective_message=msg), ctx(store, router, ["diagram", "entitas"])))
    assert msg.replies == ["✅ Benar. Mantap."]
    assert store.get_active_quiz().answered_at is not None
    # second answer: no active quiz anymore
    msg2 = FakeMessage("/jawab lagi")
    run(refresher.jawab_command(SimpleNamespace(effective_message=msg2), ctx(store, FakeRouter(), ["lagi"])))
    assert msg2.replies == [texts.STUDY_NO_ACTIVE_QUIZ]


def test_grading_ai_failure_keeps_quiz_open(store):
    send(store, FakeReader(8), FakeRouter(GOOD))
    msg = FakeMessage("jawabanku", reply_to=101)
    run(refresher.quiz_reply_handler(SimpleNamespace(effective_message=msg), ctx(store, FakeRouter(AIUnavailable("x")))))
    assert msg.replies == [texts.STUDY_AI_UNAVAILABLE]
    assert store.get_active_quiz().answered_at is None


def test_grade_prompt_contains_question_expected_and_answer(store):
    send(store, FakeReader(8), FakeRouter(GOOD))
    seen = {}

    class R:
        async def chat(self, messages, **kw):
            seen["m"] = messages
            return SimpleNamespace(text=" ok ", model="m")

    out = run(refresher.grade_answer(R(), store.get_active_quiz(), "jwb"))
    body = seen["m"][1]["content"]
    assert out == "ok" and "Apa itu ERD?" in body and "Diagram entitas" in body and "jwb" in body


# --- reply routing before capture (9.6) ---

def test_is_quiz_reply(store):
    send(store, FakeReader(8), FakeRouter(GOOD))
    assert refresher.is_quiz_reply(FakeMessage("a", reply_to=101), store)
    assert not refresher.is_quiz_reply(FakeMessage("a", reply_to=999), store)
    assert not refresher.is_quiz_reply(FakeMessage("a"), store)


def test_is_quiz_reply_without_quiz(store):
    assert not refresher.is_quiz_reply(FakeMessage("a", reply_to=101), store)
