"""Unit tests for scoped study generation. Validates: Requirements 9.4, 9.6, 9.7, 10.1, 10.2, 10.3"""
from __future__ import annotations

import asyncio
import json
import random
from datetime import datetime
from types import SimpleNamespace

import pytest

from app import texts
from app.memory.hindsight import Fact
from app.store import LOCAL_TZ, Store, to_local_iso
from app.study import refresher
from app.study.courses import ALL_SCOPE, Scope

NOW = datetime(2025, 3, 10, 6, 0, tzinfo=LOCAL_TZ)
BANK = "courses"

GOOD = json.dumps(
    {
        "concepts": [{"title": f"K{i}", "summary": f"S{i}"} for i in range(3)],
        "quiz": {"question": "Apa itu ERD?", "expected_answer": "Diagram entitas"},
    }
)


def make_facts():
    facts = []
    for folder in ("datamining", "datamining2", "basisdata"):
        for i in range(6):
            facts.append(
                Fact(
                    id=f"{folder}-{i}",
                    text=f"fakta {folder} {i}",
                    document_id=f"{BANK}/{folder}/file{i}.md",
                )
            )
    return facts


class Reader:
    def __init__(self, facts):
        self.facts = facts

    async def list_memories(self, bank, limit, offset):
        return self.facts[offset : offset + limit]


class Router:
    def __init__(self, reply=GOOD):
        self.reply = reply
        self.prompts = []

    async def chat(self, messages, **kw):
        self.prompts.append(messages[1]["content"])
        return SimpleNamespace(text=self.reply, model="m")


class Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append(text)
        return SimpleNamespace(message_id=100 + len(self.sent))


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


def run(coro):
    return asyncio.run(coro)


def select(store, scope, facts=None):
    return run(
        refresher.select_concepts(
            Reader(facts or make_facts()), store, now=NOW, rng=random.Random(0), scope=scope
        )
    )


def test_matkul_scope_never_yields_other_folders(store):
    for _ in range(5):
        picked = select(store, Scope("matkul", "datamining"))
        assert picked
        assert all(f.document_id.startswith(f"{BANK}/datamining/") for f in picked)


def test_prefix_course_name_does_not_match_longer_name(store):
    picked = select(store, Scope("matkul", "datamining2"))
    assert {f.id.rsplit("-", 1)[0] for f in picked} == {"datamining2"}


def test_unknown_matkul_gives_no_material(store):
    assert select(store, Scope("matkul", "tidakada")) == []


def test_all_scope_uses_every_folder(store):
    picked = select(store, ALL_SCOPE, make_facts())
    assert len(picked) == refresher.PICK_COUNT


def test_reset_keeps_history_of_other_courses(store):
    other = ["datamining2-0", "datamining2-1", "basisdata-0"]
    store.record_study_use(BANK, other, to_local_iso(NOW))
    # exhaust the datamining pool so the scoped reset triggers
    store.record_study_use(BANK, [f"datamining-{i}" for i in range(6)], to_local_iso(NOW))
    picked = select(store, Scope("matkul", "datamining"))
    assert len(picked) == refresher.PICK_COUNT
    assert all(f.id.startswith("datamining-") for f in picked)
    remaining = store.recent_study_ids(BANK)
    assert set(other) <= remaining
    assert not any(i.startswith("datamining-") for i in remaining)


def test_all_scope_reset_clears_whole_bank(store):
    facts = make_facts()
    store.record_study_use(BANK, [f.id for f in facts], to_local_iso(NOW))
    select(store, ALL_SCOPE, facts)
    assert store.recent_study_ids(BANK) == set()


def test_quiz_header_shows_scope_label(store):
    bot = Bot()
    status = run(
        refresher.send_study(
            bot, 1, store, Reader(make_facts()), Router(GOOD),
            quiz_only=True, now=NOW, rng=random.Random(1),
            scope=Scope("matkul", "datamining"),
        )
    )
    assert status == "sent"
    assert bot.sent[0].startswith(texts.STUDY_SCOPE_LINE.format(label="datamining"))


def test_refresher_header_shows_scope_label(store):
    bot = Bot()
    run(
        refresher.send_study(
            bot, 1, store, Reader(make_facts()), Router(GOOD),
            now=NOW, rng=random.Random(1), scope=ALL_SCOPE,
        )
    )
    assert texts.STUDY_SCOPE_LINE.format(label=texts.SCOPE_ALL_LABEL) in bot.sent[0]


def test_no_scope_has_no_scope_line(store):
    bot = Bot()
    run(
        refresher.send_study(
            bot, 1, store, Reader(make_facts()), Router(GOOD),
            now=NOW, rng=random.Random(1),
        )
    )
    assert "📘" not in bot.sent[0]


def test_only_pool_facts_reach_router_and_usage_recorded(store):
    router = Router(GOOD)
    bot = Bot()
    run(
        refresher.send_study(
            bot, 1, store, Reader(make_facts()), router,
            now=NOW, rng=random.Random(1), scope=Scope("matkul", "datamining2"),
        )
    )
    assert router.prompts and all("datamining2" in line for line in router.prompts[0].splitlines())
    used = store.recent_study_ids(BANK)
    assert len(used) == refresher.PICK_COUNT
    assert all(i.startswith("datamining2-") for i in used)


def test_no_usage_recorded_when_no_material(store):
    bot = Bot()
    status = run(
        refresher.send_study(
            bot, 1, store, Reader(make_facts()), Router(GOOD),
            now=NOW, scope=Scope("matkul", "tidakada"),
        )
    )
    assert status == "no_material" and bot.sent == []
    assert store.recent_study_ids(BANK) == set()
