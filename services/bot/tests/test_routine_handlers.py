"""Handler tests for /routine, rt:/rd: callbacks and Edit_Prompt replies (task 14.6)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from app.routines import handlers as h
from app.routines.engine import RoutineEngine
from app.routines.repo import RoutineRepo
from app.store import Store
from tests.conftest import FakeClock

USER = 42


class Msg:
    _next = 1000

    def __init__(self, text="", reply_to=None):
        Msg._next += 1
        self.message_id = Msg._next
        self.text = text
        self.reply_to_message = reply_to
        self.chat_id = 1
        self.sent: list[tuple] = []

    async def reply_text(self, text, **kw):
        m = Msg(text)
        self.sent.append((text, kw))
        return m


class Query:
    def __init__(self, data, message):
        self.data = data
        self.message = message
        self.answers: list = []
        self.edits: list[str] = []

    async def answer(self, text=None, **kw):
        self.answers.append(text)

    async def edit_message_text(self, text, **kw):
        self.edits.append(text)


class Runner:
    def __init__(self):
        self.busy = False
        self.calls = 0

    def request_manual(self, routine):
        self.calls += 1
        if self.busy:
            return False
        self.busy = True
        return True


@pytest.fixture
def env(tmp_path):
    clock = FakeClock(datetime(2025, 1, 6, 0, 0, tzinfo=timezone.utc))
    store = Store(str(tmp_path / "bot.db"))
    repo = RoutineRepo(store)
    runner = Runner()
    engine = RoutineEngine(repo, store, runner, None, USER, clock, 15)
    reader = NS(discover_banks=None, fallback_banks=lambda: ("personal", "quiz-gamma"))
    bot_data = {
        "settings": NS(allowed_user_id=USER, tz="Asia/Makassar"),
        "routine_repo": repo,
        "routine_engine": engine,
        "routine_runner": runner,
        "hindsight": reader,
        "router": None,
        "clock": clock,
    }
    ctx = NS(application=NS(bot_data=bot_data), bot=None)
    return NS(repo=repo, ctx=ctx, runner=runner, clock=clock)


def upd(message=None, query=None, uid=USER):
    return NS(
        effective_user=NS(id=uid),
        effective_message=message,
        callback_query=query,
    )


def run(coro):
    return asyncio.run(coro)


def test_create_save_once_and_list(env):
    msg = Msg("/routine baru tiap hari jam 08:00 WITA ingatkan minum obat")
    run(h.routine_command(upd(msg), env.ctx))
    assert "Draf rutinitas" in msg.sent[0][0]
    draft_id = next(iter(_drafts(env)))
    card = Msg()
    for _ in range(2):
        q = Query(f"rd:s:{draft_id}", card)
        run(h.routine_callback(upd(query=q), env.ctx))
        assert q.answers == [None]
    assert len(env.repo.list_routines()) == 1
    lst = Msg("/routine")
    run(h.routine_command(upd(lst), env.ctx))
    assert "Rutinitas kamu" in lst.sent[0][0]


def _drafts(env):
    with env.repo._store.transaction() as c:
        return [r["id"] for r in c.execute("SELECT id FROM routine_draft")]


def test_other_user_ignored(env):
    msg = Msg("/routine")
    run(h.routine_command(upd(msg, uid=7), env.ctx))
    assert msg.sent == []


def test_run_now_busy_and_deleted(env):
    msg = Msg("/routine baru tiap hari jam 08:00 WITA ingatkan minum obat")
    run(h.routine_command(upd(msg), env.ctx))
    rid = _save(env)
    q1 = Query(f"rt:r:{rid}", Msg())
    run(h.routine_callback(upd(query=q1), env.ctx))
    q2 = Query(f"rt:r:{rid}", Msg())
    run(h.routine_callback(upd(query=q2), env.ctx))
    assert q1.answers == ["Dijalankan, hasilnya segera dikirim."]
    assert q2.answers == ["Sedang berjalan."]
    q3 = Query(f"rt:dy:{rid}", Msg())
    run(h.routine_callback(upd(query=q3), env.ctx))
    q4 = Query(f"rt:o:{rid}", Msg())
    run(h.routine_callback(upd(query=q4), env.ctx))
    assert "nggak ditemukan" in q4.edits[0]


def _save(env):
    draft_id = _drafts(env)[-1]
    routine, _ = env.repo.save_draft(draft_id, env.clock.now())
    return routine.id


def test_edit_name_invalid_keeps_prompt_then_valid(env):
    run(h.routine_command(upd(Msg("/routine baru tiap hari jam 08:00 WITA cek email")), env.ctx))
    rid = _save(env)
    card = Msg()
    q = Query(f"rt:ef:{rid}:n", card)
    run(h.routine_callback(upd(query=q), env.ctx))
    assert len(card.sent) == 1
    prompt_msg = Msg("prompt")
    env.repo.put_prompt(prompt_msg.message_id, "routine", str(rid), "name", env.clock.now())
    bad = Msg("x" * 61, reply_to=prompt_msg)
    run(h.routine_input_handler(upd(bad), env.ctx))
    assert env.repo.get_prompt(prompt_msg.message_id) is not None
    assert env.repo.get_routine(rid).name != "x" * 61
    ok = Msg("Nama baru", reply_to=prompt_msg)
    run(h.routine_input_handler(upd(ok), env.ctx))
    assert env.repo.get_routine(rid).name == "Nama baru"


def test_expired_prompt_changes_nothing(env):
    run(h.routine_command(upd(Msg("/routine baru tiap hari jam 08:00 WITA cek email")), env.ctx))
    rid = _save(env)
    prompt_msg = Msg("prompt")
    env.repo.put_prompt(prompt_msg.message_id, "routine", str(rid), "name", env.clock.now())
    env.clock.advance(61 * 60)
    reply = Msg("Baru", reply_to=prompt_msg)
    run(h.routine_input_handler(upd(reply), env.ctx))
    assert "kedaluwarsa" in reply.sent[0][0]
    assert env.repo.get_routine(rid).name != "Baru"
