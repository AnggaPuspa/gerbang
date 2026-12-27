"""Unit tests for quiz and scheduled flows with an Active Matkul.

Validates: Requirements 9.1, 9.2, 9.8, 11.1-11.4, 12.1-12.5, 15.5
"""
from __future__ import annotations

import asyncio
import json
import random
import sqlite3
from types import SimpleNamespace

import pytest

from app import texts
from app.ai.openrouter import AIUnavailable
from app.memory.hindsight import Fact, HindsightError
from app.store import Store
from app.study import courses, refresher
from app.study.courses import ALL_SCOPE, Scope

GOOD = json.dumps(
    {
        "concepts": [{"title": f"K{i}", "summary": f"S{i}"} for i in range(3)],
        "quiz": {"question": "Apa itu ERD?", "expected_answer": "Diagram entitas"},
    }
)

BRIDGE_SCHEMA = """
CREATE TABLE files (
    rel_path TEXT PRIMARY KEY, bank_id TEXT, document_id TEXT, status TEXT,
    size INTEGER, mtime_ns INTEGER, sha256 TEXT, attempts INTEGER DEFAULT 0,
    last_error TEXT, not_before REAL, queued_at REAL, synced_at REAL, updated_at REAL
)
"""
SECRET_FILE = "courses/rahasia-matkul/rahasia-file.pdf"


def make_bridge(path, rows):
    conn = sqlite3.connect(path)
    conn.execute(BRIDGE_SCHEMA)
    for rel, status in rows:
        conn.execute(
            "INSERT INTO files (rel_path, bank_id, document_id, status) VALUES (?,?,?,?)",
            (rel, "courses", f"drive:{rel}", status),
        )
    conn.commit()
    conn.close()


class FakeReader:
    """Facts spread over two courses: datamining (8) and basisdata (8)."""

    def __init__(self, error=None, matkul=("datamining", "basisdata")):
        self.error = error
        self.facts = [
            Fact(id=f"{m}-{i}", text=f"fakta {m} {i}", document_id=f"drive:courses/{m}/f{i}.pdf")
            for m in matkul
            for i in range(8)
        ]

    async def list_memories(self, bank, limit, offset):
        if self.error:
            raise self.error
        return self.facts[offset : offset + limit]


class FakeRouter:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts: list[str] = []

    async def chat(self, messages, **kw):
        self.prompts.append("\n".join(m["content"] for m in messages))
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return SimpleNamespace(text=r, model="m")


class FakeBot:
    def __init__(self):
        self.sent: list[tuple[str, object]] = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((text, kw.get("reply_markup")))
        return SimpleNamespace(message_id=100 + len(self.sent))


class FakeMessage:
    chat_id = 1

    def __init__(self):
        self.replies: list[tuple[str, object]] = []

    async def reply_text(self, text, **kw):
        self.replies.append((text, kw.get("reply_markup")))


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


def run(coro):
    return asyncio.run(coro)


def command_ctx(store, reader, router, bridge_path="missing.db", bot=None):
    data = {
        "store": store,
        "router": router,
        "hindsight": reader,
        "settings": SimpleNamespace(bridge_db_path=bridge_path),
        "allowed_user_id": 1,
    }
    return SimpleNamespace(
        application=SimpleNamespace(bot_data=data), args=None, bot=bot or FakeBot()
    )


def call(handler, store, reader, router, **kw):
    msg = FakeMessage()
    ctx = command_ctx(store, reader, router, **kw)
    run(handler(SimpleNamespace(effective_message=msg), ctx))
    return msg, ctx


def has_keyboard(markup) -> bool:
    return markup is not None and bool(markup.inline_keyboard)


def has_picker(markup) -> bool:
    # A sent study message now carries the sq: quiz buttons; it must never carry the mk: picker.
    return markup is not None and any(
        (b.callback_data or '').startswith('mk:') for row in markup.inline_keyboard for b in row
    )


# ---- /quiz and /refresher with an Active Matkul (9.1) -------------------------


@pytest.mark.parametrize(
    "handler,marker",
    [(refresher.quiz_command, "❓"), (refresher.refresher_command, "Refresher")],
)
def test_active_matkul_sends_scoped_study_without_picker(store, handler, marker, tmp_path):
    courses.set_scope(store, Scope("matkul", "datamining"))
    router = FakeRouter(GOOD)
    msg, ctx = call(handler, store, FakeReader(), router)
    assert msg.replies == []  # no picker
    sent_text, markup = ctx.bot.sent[0]
    assert marker in sent_text and "📘 Matkul: datamining" in sent_text
    assert not has_picker(markup)
    assert "basisdata" not in router.prompts[0] and "datamining" in router.prompts[0]


def test_all_scope_uses_every_course(store):
    courses.set_scope(store, ALL_SCOPE)
    msg, ctx = call(refresher.quiz_command, store, FakeReader(), FakeRouter(GOOD))
    assert msg.replies == []
    assert f"📘 Matkul: {texts.SCOPE_ALL_LABEL}" in ctx.bot.sent[0][0]


# ---- without an Active Matkul (9.2) -------------------------------------------


@pytest.mark.parametrize("handler,purpose", [(refresher.quiz_command, "q"), (refresher.refresher_command, "r")])
def test_no_active_matkul_shows_picker_with_purpose(store, handler, purpose):
    router = FakeRouter()
    msg, ctx = call(handler, store, FakeReader(), router)
    text, markup = msg.replies[0]
    assert has_keyboard(markup)
    data = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert data and all(d.startswith(f"mk:{purpose}:") for d in data)
    assert ctx.bot.sent == [] and router.prompts == []


# ---- empty Matkul (11.1-11.3) -------------------------------------------------


def test_empty_matkul_without_pending_files_shows_picker(store, tmp_path):
    bridge = tmp_path / "bridge.db"
    make_bridge(bridge, [("courses/datamining/a.pdf", "synced")])
    courses.set_scope(store, Scope("matkul", "kosong"))
    msg, ctx = call(refresher.quiz_command, store, FakeReader(), FakeRouter(), bridge_path=str(bridge))
    assert msg.replies[0][0] == texts.STUDY_MATKUL_EMPTY.format(label="kosong")
    assert has_keyboard(msg.replies[1][1])  # picker shown again
    assert ctx.bot.sent == []
    assert courses.get_scope(store) == Scope("matkul", "kosong")


def test_empty_matkul_with_pending_files_mentions_processing(store, tmp_path):
    bridge = tmp_path / "bridge.db"
    make_bridge(bridge, [("courses/baru/a.pdf", "pending")])
    courses.set_scope(store, Scope("matkul", "baru"))
    msg, ctx = call(refresher.refresher_command, store, FakeReader(), FakeRouter(), bridge_path=str(bridge))
    first = msg.replies[0][0]
    assert texts.STUDY_MATKUL_EMPTY.format(label="baru") in first
    assert texts.STUDY_MATKUL_PENDING.format(label="baru") in first
    assert has_keyboard(msg.replies[1][1])
    assert courses.get_scope(store) == Scope("matkul", "baru")


def test_empty_matkul_keeps_waiting_quiz(store):
    courses.set_scope(store, Scope("matkul", "datamining"))
    call(refresher.quiz_command, store, FakeReader(), FakeRouter(GOOD))
    before = store.get_active_quiz()
    courses.set_scope(store, Scope("matkul", "kosong"))
    call(refresher.quiz_command, store, FakeReader(), FakeRouter())
    assert store.get_active_quiz() == before


# ---- Hindsight and AI failures (11.4) -----------------------------------------


@pytest.mark.parametrize(
    "reader,router,expected",
    [
        (FakeReader(error=HindsightError("x")), FakeRouter(), texts.STUDY_HINDSIGHT_DOWN),
        (FakeReader(), FakeRouter(AIUnavailable("x")), texts.STUDY_AI_UNAVAILABLE),
    ],
)
def test_failures_show_notice_and_no_picker(store, reader, router, expected):
    courses.set_scope(store, Scope("matkul", "datamining"))
    msg, ctx = call(refresher.quiz_command, store, reader, router)
    assert msg.replies == [(expected, None)]
    assert ctx.bot.sent == []


# ---- changing scope keeps the waiting quiz (9.8) ------------------------------


def test_changing_scope_keeps_waiting_quiz_and_grading(store):
    courses.set_scope(store, Scope("matkul", "datamining"))
    call(refresher.quiz_command, store, FakeReader(), FakeRouter(GOOD))
    before = store.get_active_quiz()

    courses.set_scope(store, Scope("matkul", "basisdata"))
    assert store.get_active_quiz() == before

    router = FakeRouter("✅ Benar.")
    msg = FakeMessage()
    ctx = command_ctx(store, FakeReader(), router)
    ctx.args = ["diagram", "entitas"]
    run(refresher.jawab_command(SimpleNamespace(effective_message=msg), ctx))
    assert store.get_active_quiz().answered_at is not None
    assert "Apa itu ERD?" in router.prompts[0] and "Diagram entitas" in router.prompts[0]


# ---- scheduled refresher (12.1-12.5) ------------------------------------------


def scheduled(store, reader, router, bot=None):
    bot = bot or FakeBot()
    status = run(refresher.send_scheduled_refresher(bot, 1, store, reader, router))
    return status, bot


def test_scheduled_uses_active_matkul(store):
    courses.set_scope(store, Scope("matkul", "basisdata"))
    router = FakeRouter(GOOD)
    status, bot = scheduled(store, FakeReader(), router)
    assert status == "sent"
    text, markup = bot.sent[0]
    assert "📘 Matkul: basisdata" in text and not has_picker(markup)
    assert "datamining" not in router.prompts[0]


def test_scheduled_without_scope_uses_all(store):
    status, bot = scheduled(store, FakeReader(), FakeRouter(GOOD))
    assert status == "sent"
    assert f"📘 Matkul: {texts.SCOPE_ALL_LABEL}" in bot.sent[0][0]
    assert not has_picker(bot.sent[0][1])


def test_scheduled_falls_back_to_all_when_matkul_empty(store):
    courses.set_scope(store, Scope("matkul", "kosong"))
    status, bot = scheduled(store, FakeReader(), FakeRouter(GOOD))
    assert status == "sent" and len(bot.sent) == 1
    assert f"📘 Matkul: {texts.SCOPE_ALL_LABEL}" in bot.sent[0][0]
    assert courses.get_scope(store) == Scope("matkul", "kosong")  # choice unchanged


@pytest.mark.parametrize(
    "reader,router",
    [
        (FakeReader(error=HindsightError("x")), FakeRouter()),
        (FakeReader(), FakeRouter(AIUnavailable("x"))),
        (FakeReader(matkul=()), FakeRouter()),
    ],
)
def test_scheduled_skips_cleanly_on_failure(store, reader, router):
    courses.set_scope(store, Scope("matkul", "datamining"))
    status, bot = scheduled(store, reader, router)
    assert status != "sent" and bot.sent == []


def test_scheduled_skips_on_unexpected_error(store):
    class Boom(FakeBot):
        async def send_message(self, chat_id, text, **kw):
            raise RuntimeError("telegram down")

    status, _ = scheduled(store, FakeReader(), FakeRouter(GOOD), bot=Boom())
    assert status == "error"


# ---- Router never sees the course list or bridge.db (15.5) --------------------


def test_router_never_receives_course_list_or_bridge_rows(store, tmp_path):
    bridge = tmp_path / "bridge.db"
    make_bridge(bridge, [(SECRET_FILE, "synced"), ("courses/datamining/a.pdf", "synced")])
    router = FakeRouter(GOOD, GOOD)
    # picker flow + study flow, with the scan reading the real fixture
    msg, _ = call(refresher.quiz_command, store, FakeReader(), router, bridge_path=str(bridge))
    assert has_keyboard(msg.replies[0][1])
    courses.set_scope(store, Scope("matkul", "datamining"))
    call(refresher.quiz_command, store, FakeReader(), router, bridge_path=str(bridge))
    scheduled(store, FakeReader(), router)
    assert router.prompts
    for prompt in router.prompts:
        assert "rahasia" not in prompt and "basisdata" not in prompt
        assert "bridge" not in prompt.lower()
