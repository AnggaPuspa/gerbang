"""Property test for draft streaming (task 9.2).

The chat_stream fallback/reset tests with httpx.MockTransport already live in
tests/test_ui_streaming_examples.py, so they are not repeated here.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import httpx
from hypothesis import HealthCheck, given, settings, strategies as st
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError, TimedOut

from app.memory import ask
from app.memory.hindsight import Fact
from app.ui.streaming import DRAFT_MAX_CHARS, DraftStreamer
from tests.conftest import FakeClock
from tests.test_ask import FakeReader

TELEGRAM_MAX = 4096
MIN_INTERVAL = 1.0

TEXT = st.text(alphabet="ab <>*_`\n", max_size=60)
BIG_TEXT = st.integers(min_value=3500, max_value=4600).map(lambda n: "x" * n)

OPS = st.one_of(
    st.just(("start", None)),
    st.tuples(st.just("status"), TEXT),
    st.tuples(st.just("feed"), st.one_of(TEXT, TEXT, TEXT, BIG_TEXT)),
    st.just(("reset", None)),
    st.just(("finish", None)),
    st.tuples(st.just("advance"), st.sampled_from([0.0, 0.1, 0.5, 0.99, 1.0, 1.5, 5.0])),
)

ERRORS = [
    RuntimeError("x"),
    ValueError("x"),
    AttributeError("x"),
    asyncio.TimeoutError(),
    httpx.ConnectError("x"),
    TelegramError("x"),
    BadRequest("x"),
    Forbidden("x"),
    NetworkError("x"),
    TimedOut(),
    RetryAfter(1),
]


class RecordingBot:
    def __init__(self, clock: FakeClock, fail_at: int | None = None, error: Exception | None = None):
        self.clock = clock
        self.calls: list[tuple] = []  # (time, kwargs) of every call, incl. failing
        self.fail_at = fail_at
        self.error = error

    async def send_message_draft(self, **kw):
        self.calls.append((self.clock.now(), kw))
        if self.fail_at is not None and len(self.calls) > self.fail_at:
            raise self.error
        return True


def _run(coro):
    return asyncio.run(coro)


# Feature: telegram-ui-overhaul, Property 11: Streaming is throttled and soft
# **Validates: Requirements 10.2, 10.4**
@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(ops=st.lists(OPS, max_size=40))
def test_property_streaming_is_throttled(ops):
    clock = FakeClock()
    bot = RecordingBot(clock)
    streamer = DraftStreamer(bot, 1, enabled=True, clock=clock, min_interval=MIN_INTERVAL)

    # (time index into bot.calls, origin) so that throttling is checked per origin
    origins: list[str] = []
    finished = False

    async def go():
        nonlocal finished
        for op, arg in ops:
            before = len(bot.calls)
            if op == "start":
                await streamer.start()
            elif op == "status":
                await streamer.status(arg)
            elif op == "feed":
                await streamer.feed(arg)
            elif op == "reset":
                await streamer.reset()
            elif op == "finish":
                await streamer.finish()
                finished = True
            else:
                clock.advance(arg)
            new = len(bot.calls) - before
            assert new <= 1
            if new:
                assert not finished, "draft sent after finish"
                origins.append(op)

    _run(go())

    assert len(origins) == len(bot.calls)
    ids = {kw["draft_id"] for _, kw in bot.calls}
    assert len(ids) <= 1 and 0 not in ids  # one constant, non-zero id per answer
    for _, kw in bot.calls:
        assert set(kw) == {"chat_id", "draft_id", "text"}  # no parse_mode: plain text
        assert "parse_mode" not in kw
        assert len(kw["text"]) <= DRAFT_MAX_CHARS <= TELEGRAM_MAX
    # Streamed text drafts are throttled; start/status are explicit, single pushes.
    for i in range(1, len(bot.calls)):
        if origins[i] == "feed":
            gap = bot.calls[i][0] - bot.calls[i - 1][0]
            assert gap >= timedelta(seconds=MIN_INTERVAL)


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    ops=st.lists(OPS, max_size=30),
    error=st.sampled_from(ERRORS),
    fail_at=st.integers(min_value=0, max_value=4),
)
def test_property_bot_errors_never_escape_and_stop_drafts(ops, error, fail_at):
    clock = FakeClock()
    bot = RecordingBot(clock, fail_at=fail_at, error=error)
    streamer = DraftStreamer(bot, 1, enabled=True, clock=clock)

    async def go():
        for op, arg in ops:
            if op == "advance":
                clock.advance(arg)
            elif arg is None:
                await getattr(streamer, op)()
            else:
                await getattr(streamer, op)(arg)

    _run(go())  # must not raise
    # After the first failure the streamer is disabled: at most one failing call.
    assert len(bot.calls) <= fail_at + 1


class _Router:
    def __init__(self, text, parts, with_reset):
        self.text, self.parts, self.with_reset = text, parts, with_reset

    async def chat(self, messages, **kw):
        return SimpleNamespace(text=self.text)

    async def chat_stream(self, messages, on_delta, **kw):
        for p in self.parts:
            await on_delta(p)
        if self.with_reset:
            await on_delta(None)
        return SimpleNamespace(text=self.text)


def _ask(router, streamer):
    reader = FakeReader(data={"personal": [Fact("1", "Nama saya Budi", score=0.9)]})
    return _run(ask.run_ask("/ask siapa saya", reader, router, streamer=streamer))


# Feature: telegram-ui-overhaul, Property 11: Streaming is throttled and soft
# **Validates: Requirements 10.2, 10.4**
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    text=st.text(alphabet="abc .\n", min_size=1, max_size=80).filter(lambda t: t.strip()),
    parts=st.lists(TEXT, max_size=6),
    with_reset=st.booleans(),
    error=st.sampled_from(ERRORS),
    fail_at=st.integers(min_value=0, max_value=5),
)
def test_property_run_ask_result_unchanged_by_draft_errors(text, parts, with_reset, error, fail_at):
    plain = _ask(_Router(text, parts, with_reset), None)
    clock = FakeClock()
    bot = RecordingBot(clock, fail_at=fail_at, error=error)
    streamer = DraftStreamer(bot, 1, enabled=True, clock=clock)
    streamed = _ask(_Router(text, parts, with_reset), streamer)  # no exception escapes
    assert streamed == plain
    assert not streamer.active
