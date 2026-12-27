"""Example tests for the ``agent`` routine kind in RoutineRunner (personal-agent task 8.3).

Requirements 14.1, 14.4, 14.5, 14.6, 14.8.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.agent import copy as agent_copy
from app.agent.llm import AgentTimeout, AgentUnavailable
from app.agent.runner import AgentResult
from app.routines.engine import RoutineEngine
from app.routines.model import BankScope, ScheduleSpec
from app.routines.repo import RoutineRepo
from app.routines.runner import MANUAL_SUFFIX, RoutineRunner
from app.store import Store
from app import texts
from tests.conftest import FakeBot, FakeClock

START = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)
SCHEDULED = START + timedelta(hours=1)
PROMPT = "Cek tugas hari ini"


class ScriptedAgent:
    """Fake AgentRunner: returns or raises the scripted outcome and records calls."""

    def __init__(self, outcome) -> None:
        self.outcome = outcome
        self.calls: list[tuple] = []

    async def run(self, req, ctx):
        self.calls.append((req, ctx))
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return AgentResult(text=self.outcome)


def _daily(hour: int = 1) -> ScheduleSpec:
    return ScheduleSpec(kind="daily", tz="UTC", time=time(hour, 0))


def _build(tmp_path, agent, *, clock=None):
    store = Store(str(tmp_path / "bot.db"))
    clock = clock or FakeClock(START)
    repo = RoutineRepo(store)
    bot = FakeBot()
    settings = SimpleNamespace(agent_routine_timeout_seconds=120)
    runner = RoutineRunner(repo, store, None, None, settings, bot, 42, clock)
    runner.agent_runner = agent
    runner.bot_data = {"marker": 1}
    engine = RoutineEngine(repo, store, runner, bot, 42, clock, 15)
    routine = repo.create_routine(
        "Pagi", "agent", _daily(), PROMPT, BankScope("none"), clock.now()
    )
    return store, clock, repo, bot, runner, engine, routine


def _texts(bot) -> list[str]:
    return [m.text for m in bot.sent]


def _run_log(store, routine_id):
    with store.transaction() as c:
        return [
            tuple(r)
            for r in c.execute(
                "SELECT state, detail FROM routine_run WHERE routine_id=?", (routine_id,)
            ).fetchall()
        ]


async def _scheduled(runner, engine, clock, seconds=10):
    runner.start()
    clock.advance(hours=1, seconds=seconds)
    await engine.tick()
    await runner.drain()
    await runner.stop()


def _go(coro):
    return asyncio.run(coro)


def test_normal_answer_is_sent_with_bold_header_and_recorded_ok(tmp_path):
    agent = ScriptedAgent("Ada **2 tugas** hari ini.")
    store, clock, repo, bot, runner, engine, r = _build(tmp_path, agent)
    try:
        _go(_scheduled(runner, engine, clock))
        sent = _texts(bot)
        assert len(sent) == 1
        assert sent[0].startswith("<b>Pagi</b>\n\n")
        assert "<b>2 tugas</b>" in sent[0]
        assert bot.sent[0].parse_mode == "HTML"
        assert _run_log(store, r.id) == [("sent", None)]
        assert repo.get_routine(r.id).last_result == "ok"
    finally:
        store.close()


def test_request_fields(tmp_path):
    agent = ScriptedAgent("halo")
    store, clock, repo, bot, runner, engine, r = _build(tmp_path, agent)
    try:
        _go(_scheduled(runner, engine, clock))
        assert len(agent.calls) == 1
        req, ctx = agent.calls[0]
        assert req.mode == "routine"
        assert req.text == PROMPT
        assert req.on_status is None
        assert not req.images and not req.context
        assert ctx.mode == "routine"
        assert ctx.chat_id == 42
        assert ctx.bot is bot
        assert ctx.bot_data == {"marker": 1}
        assert ctx.now == clock.now()
    finally:
        store.close()


@pytest.mark.parametrize(
    "reply", ["[[DIAM]]", "", "   \n ", '"[[DIAM]]"', "`[[diam]]`", "\n[[DIAM]] \n"]
)
def test_quiet_reply_sends_nothing_and_records_quiet(tmp_path, reply):
    agent = ScriptedAgent(reply)
    store, clock, repo, bot, runner, engine, r = _build(tmp_path, agent)
    try:
        _go(_scheduled(runner, engine, clock))
        assert bot.sent == []
        assert _run_log(store, r.id) == [("sent", "quiet")]
        assert repo.get_routine(r.id).last_result == "ok"
    finally:
        store.close()


def test_marker_with_other_text_is_not_quiet(tmp_path):
    agent = ScriptedAgent("[[DIAM]] tapi ada kabar")
    store, clock, repo, bot, runner, engine, r = _build(tmp_path, agent)
    try:
        _go(_scheduled(runner, engine, clock))
        assert len(bot.sent) == 1
        assert _run_log(store, r.id) == [("sent", None)]
    finally:
        store.close()


def test_late_run_has_late_suffix(tmp_path):
    agent = ScriptedAgent("isi")
    store, clock, repo, bot, runner, engine, r = _build(tmp_path, agent)
    try:
        _go(_scheduled(runner, engine, clock, seconds=300))
        sent = _texts(bot)
        assert len(sent) == 1
        assert sent[0].startswith("<b>Pagi</b> (terlambat)\n\n")
    finally:
        store.close()


def test_long_answer_is_split_into_chunks_under_limit(tmp_path):
    long_answer = "\n\n".join(f"Paragraf {i} " + "kata " * 60 for i in range(40))
    agent = ScriptedAgent(long_answer)
    store, clock, repo, bot, runner, engine, r = _build(tmp_path, agent)
    try:
        _go(_scheduled(runner, engine, clock))
        sent = _texts(bot)
        assert len(sent) > 1
        assert all(len(t) <= 4096 for t in sent)
        assert sent[0].startswith("<b>Pagi</b>\n\n")
        assert all(not t.startswith("<b>Pagi</b>") for t in sent[1:])
        assert _run_log(store, r.id) == [("sent", None)]
    finally:
        store.close()


def test_html_in_answer_is_escaped(tmp_path):
    agent = ScriptedAgent("a <script>x</script> & b")
    store, clock, repo, bot, runner, engine, r = _build(tmp_path, agent)
    try:
        _go(_scheduled(runner, engine, clock))
        assert "<script>" not in _texts(bot)[0]
        assert "&lt;script&gt;" in _texts(bot)[0]
    finally:
        store.close()


@pytest.mark.parametrize(
    "exc, detail",
    [
        (AgentUnavailable("x"), "AgentUnavailable"),
        (AgentTimeout("x"), "AgentTimeout"),
        (TimeoutError(), "TimeoutError"),
        (RuntimeError("secret text"), "RuntimeError"),
    ],
)
def test_failures_record_failed_and_send_one_notice(tmp_path, exc, detail):
    agent = ScriptedAgent(exc)
    store, clock, repo, bot, runner, engine, r = _build(tmp_path, agent)
    try:
        _go(_scheduled(runner, engine, clock))
        assert _texts(bot) == [texts.ROUTINE_RUN_FAILED_NAMED.format(name="Pagi")]
        assert _run_log(store, r.id) == [("failed", detail)]
        assert repo.get_routine(r.id).last_result == "failed"
        assert "secret text" not in _texts(bot)[0]
    finally:
        store.close()


def test_agent_runner_none_fails_with_notice(tmp_path):
    store, clock, repo, bot, runner, engine, r = _build(tmp_path, None)
    try:
        runner.bot_data = None
        _go(_scheduled(runner, engine, clock))
        assert _texts(bot) == [texts.ROUTINE_RUN_FAILED_NAMED.format(name="Pagi")]
        assert _run_log(store, r.id) == [("failed", "agent")]
    finally:
        store.close()


def test_bot_data_agent_is_used_when_attribute_is_unset(tmp_path):
    agent = ScriptedAgent("dari bot_data")
    store, clock, repo, bot, runner, engine, r = _build(tmp_path, None)
    try:
        runner.bot_data = {"agent": agent}
        _go(_scheduled(runner, engine, clock))
        assert len(agent.calls) == 1
        assert _run_log(store, r.id) == [("sent", None)]
    finally:
        store.close()


def test_pending_action_is_ignored_and_text_is_sent(tmp_path):
    class Pending(ScriptedAgent):
        async def run(self, req, ctx):
            return AgentResult(text="teks", pending=SimpleNamespace(token="t"))

    store, clock, repo, bot, runner, engine, r = _build(tmp_path, Pending(""))
    try:
        _go(_scheduled(runner, engine, clock))
        assert len(bot.sent) == 1 and "teks" in bot.sent[0].text
        assert _run_log(store, r.id) == [("sent", None)]
    finally:
        store.close()


# ------------------------------------------------------------- manual runs


def _snapshot(store, repo, routine_id):
    with store.transaction() as c:
        runs = [tuple(x) for x in c.execute("SELECT * FROM routine_run").fetchall()]
    return repo.get_routine(routine_id), runs


async def _manual(runner, routine):
    runner.start()
    assert runner.request_manual(routine) is True
    await runner.drain()
    await runner.stop()


def test_manual_run_normal_answer_has_manual_suffix_and_leaves_state(tmp_path):
    agent = ScriptedAgent("jawaban")
    store, clock, repo, bot, runner, engine, r = _build(tmp_path, agent)
    try:
        before = _snapshot(store, repo, r.id)
        _go(_manual(runner, repo.get_routine(r.id)))
        sent = _texts(bot)
        assert len(sent) == 1
        assert sent[0].startswith(f"<b>Pagi</b>{MANUAL_SUFFIX}\n\n")
        assert "jawaban" in sent[0]
        assert _snapshot(store, repo, r.id) == before
    finally:
        store.close()


def test_manual_run_quiet_shows_notice_and_leaves_state(tmp_path):
    agent = ScriptedAgent("[[DIAM]]")
    store, clock, repo, bot, runner, engine, r = _build(tmp_path, agent)
    try:
        before = _snapshot(store, repo, r.id)
        _go(_manual(runner, repo.get_routine(r.id)))
        sent = _texts(bot)
        assert len(sent) == 1
        assert agent_copy.QUIET_NOTICE in sent[0]
        assert sent[0].startswith(f"<b>Pagi</b>{MANUAL_SUFFIX}")
        assert _snapshot(store, repo, r.id) == before
        assert _run_log(store, r.id) == []
    finally:
        store.close()


def test_manual_run_failure_sends_notice_and_leaves_state(tmp_path):
    agent = ScriptedAgent(AgentUnavailable("x"))
    store, clock, repo, bot, runner, engine, r = _build(tmp_path, agent)
    try:
        before = _snapshot(store, repo, r.id)
        _go(_manual(runner, repo.get_routine(r.id)))
        assert _texts(bot) == [texts.ROUTINE_RUN_FAILED_NAMED.format(name="Pagi")]
        assert _snapshot(store, repo, r.id) == before
    finally:
        store.close()


# ------------------------------------------------- exactly once across restart


def test_exactly_once_across_restart(tmp_path):
    """Same occurrence is run once even when a second engine starts on the same Store file."""
    path = str(tmp_path / "bot.db")
    clock = FakeClock(START)
    agent = ScriptedAgent("sekali")
    bot = FakeBot()
    settings = SimpleNamespace(agent_routine_timeout_seconds=120)

    def build():
        store = Store(path)
        repo = RoutineRepo(store)
        runner = RoutineRunner(repo, store, None, None, settings, bot, 42, clock)
        runner.agent_runner = agent
        engine = RoutineEngine(repo, store, runner, bot, 42, clock, 15)
        return store, repo, runner, engine

    async def go():
        store, repo, runner, engine = build()
        r = repo.create_routine(
            "Pagi", "agent", _daily(), PROMPT, BankScope("none"), clock.now()
        )
        runner.start()
        clock.advance(hours=1, seconds=10)
        await engine.tick()
        await runner.drain()
        await runner.stop()
        store.close()
        # restart: new Store, repo, runner and engine on the same file
        store, repo, runner, engine = build()
        runner.start()
        await engine.start()
        await engine.tick()
        clock.advance(seconds=30)
        await engine.tick()
        await runner.drain()
        await runner.stop()
        log = _run_log(store, r.id)
        store.close()
        return log

    log = _go(go())
    assert len(agent.calls) == 1
    assert len(bot.sent) == 1
    assert log == [("sent", None)]
