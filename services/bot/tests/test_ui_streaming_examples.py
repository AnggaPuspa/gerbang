"""Example tests for draft streaming (task 9.1). The property test is task 9.2."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx

from app.config import Settings
from app.ai.openrouter import ChatResult, OpenRouterRouter
from app.memory import ask
from app.memory.hindsight import Fact
from app.ui import copy
from app.ui.streaming import DraftStreamer, make_streamer
from tests.conftest import FakeClock
from tests.test_ask import FakeReader


class DraftBot:
    def __init__(self, error: Exception | None = None):
        self.drafts: list[dict] = []
        self.error = error

    async def send_message_draft(self, **kw):
        if self.error is not None:
            raise self.error
        self.drafts.append(kw)
        return True


def run(coro):
    return asyncio.run(coro)


def make(enabled=True, bot=None):
    bot = bot or DraftBot()
    clock = FakeClock()
    return DraftStreamer(bot, 1, enabled=enabled, clock=clock), bot, clock


# --- DraftStreamer ---


def test_placeholder_first_then_status_order():
    s, bot, _ = make()

    async def go():
        await s.start()
        await s.status(copy.STREAM_STATUS_SEARCHING)
        await s.status(copy.STREAM_STATUS_COMPOSING)

    run(go())
    assert [d["text"] for d in bot.drafts] == [
        "",
        copy.STREAM_STATUS_SEARCHING,
        copy.STREAM_STATUS_COMPOSING,
    ]
    assert len({d["draft_id"] for d in bot.drafts}) == 1
    assert bot.drafts[0]["draft_id"] != 0
    assert all(set(d) == {"chat_id", "draft_id", "text"} for d in bot.drafts)


def test_throttle_one_draft_per_interval():
    s, bot, clock = make()

    async def go():
        await s.start()
        for _ in range(5):
            await s.feed("a")
        assert len(bot.drafts) == 1
        clock.advance(1.0)
        await s.feed("b")
        await s.feed("c")
        clock.advance(0.5)
        await s.feed("d")
        clock.advance(0.5)
        await s.feed("e")

    run(go())
    assert [d["text"] for d in bot.drafts] == ["", "aaaaab", "aaaaabcde"]


def test_plain_text_cut_to_last_4000_chars():
    s, bot, clock = make()

    async def go():
        await s.start()
        clock.advance(2)
        await s.feed("x" * 3000 + "y" * 3000)

    run(go())
    text = bot.drafts[-1]["text"]
    assert len(text) == 4000 and text.endswith("y") and text.startswith("x")
    assert "parse_mode" not in bot.drafts[-1]


def test_reset_clears_buffer():
    s, bot, clock = make()

    async def go():
        await s.start()
        clock.advance(2)
        await s.feed("lama")
        await s.on_delta(None)
        clock.advance(2)
        await s.feed("baru")

    run(go())
    assert bot.drafts[-1]["text"] == "baru"


def test_exception_disables_silently_and_logs_type_once(caplog):
    bot = DraftBot(error=RuntimeError("secret answer text"))
    s, _, clock = make(bot=bot)

    async def go():
        await s.start()
        clock.advance(2)
        await s.feed("halo")
        await s.status("x")
        await s.finish()

    with caplog.at_level("WARNING"):
        run(go())
    assert not s.active
    msgs = [r.getMessage() for r in caplog.records if "streaming" in r.getMessage()]
    assert len(msgs) == 1 and "RuntimeError" in msgs[0]
    assert "secret answer text" not in caplog.text


def test_disabled_sends_nothing():
    s, bot, clock = make(enabled=False)

    async def go():
        await s.start()
        await s.status("x")
        clock.advance(2)
        await s.feed("y")

    run(go())
    assert bot.drafts == []


def test_make_streamer_conditions():
    bot = DraftBot()
    router = SimpleNamespace(chat_stream=lambda *a, **k: None)
    st = SimpleNamespace(ask_streaming_enabled=True, allowed_user_id=7)
    data = {"settings": st, "router": router}
    assert make_streamer(data, bot, 7) is not None
    assert make_streamer(data, bot, 8) is None  # not the allowed user's chat
    off = {"settings": SimpleNamespace(ask_streaming_enabled=False, allowed_user_id=7), "router": router}
    assert make_streamer(off, bot, 7) is None
    assert make_streamer({"settings": st, "router": SimpleNamespace(chat=None)}, bot, 7) is None
    assert make_streamer(data, SimpleNamespace(), 7) is None


# --- run_ask: final answer identical with and without streaming ---


class StreamRouter:
    def __init__(self, text="Jawaban singkat.", mode="ok"):
        self.text = text
        self.mode = mode

    async def chat(self, messages, **kw):
        return SimpleNamespace(text=self.text)

    async def chat_stream(self, messages, on_delta, **kw):
        if self.mode == "ok":
            for part in (self.text[:5], self.text[5:]):
                await on_delta(part)
        else:
            await on_delta("sebagian")
            await on_delta(None)
        return SimpleNamespace(text=self.text)


def _ask(router, streamer):
    reader = FakeReader(data={"personal": [Fact("1", "Nama saya Budi", score=0.9)]})
    return run(ask.run_ask("/ask siapa saya", reader, router, streamer=streamer))


def test_run_ask_final_answer_identical_and_draft_sequence():
    plain = _ask(StreamRouter(), None)
    s, bot, clock = make()
    streamed = _ask(StreamRouter(), s)
    assert streamed == plain and streamed.ok
    texts = [d["text"] for d in bot.drafts]
    assert texts[:3] == ["", copy.STREAM_STATUS_SEARCHING, copy.STREAM_STATUS_COMPOSING]
    assert not s.active  # finished


def test_run_ask_identical_when_draft_calls_fail():
    plain = _ask(StreamRouter(), None)
    s, _, _ = make(bot=DraftBot(error=RuntimeError("x")))
    assert _ask(StreamRouter(), s) == plain


def test_run_ask_identical_after_stream_reset():
    plain = _ask(StreamRouter(), None)
    s, _, _ = make()
    assert _ask(StreamRouter(mode="reset"), s) == plain


def test_generate_answer_without_on_delta_uses_chat():
    class OnlyChat(StreamRouter):
        async def chat_stream(self, *a, **k):
            raise AssertionError("must not stream")

    out = run(ask.generate_answer("q", [("personal", Fact("1", "f"))], OnlyChat()))
    assert out == "Jawaban singkat."


# --- OpenRouterRouter.chat_stream ---

KEYS = ("sk-or-fake-AAAA", "sk-or-fake-BBBB")


def sse(*deltas, done=True, extra=()):
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': d}}]})}\n\n" for d in deltas]
    lines = list(extra) + lines
    if done:
        lines.append("data: [DONE]\n\n")
    return httpx.Response(
        200, content="".join(lines).encode(), headers={"content-type": "text/event-stream"}
    )


def make_router(script):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        idx = KEYS.index(request.headers["Authorization"].removeprefix("Bearer "))
        return script(idx, request, requests)

    settings = Settings(
        telegram_bot_token="t",
        allowed_user_id=1,
        openrouter_api_keys=KEYS,
        openrouter_models=("chat/model",),
        openrouter_cooldown_rate_limit_seconds=60,
        openrouter_cooldown_auth_seconds=900,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenRouterRouter(settings, client=client, clock=lambda: 1000.0), requests


def stream(router, got):
    async def on_delta(x):
        got.append(x)

    return run(router.chat_stream([{"role": "user", "content": "hi"}], on_delta))


def test_chat_stream_parses_sse_and_returns_chat_result():
    def script(idx, req, reqs):
        assert json.loads(req.content)["stream"] is True
        return sse("Hel", "", "lo", extra=[": keep-alive\n\n", 'data: {"choices":[{"delta":{}}]}\n\n'])

    router, requests = make_router(script)
    got: list = []
    result = stream(router, got)
    assert got == ["Hel", "lo"]
    assert isinstance(result, ChatResult)
    assert (result.text, result.model, result.key_index) == ("Hello", "chat/model", 0)
    assert len(requests) == 1


def test_chat_stream_rotates_keys_and_cools_down_like_chat():
    def script(idx, req, reqs):
        return httpx.Response(429) if idx == 0 else sse("ok")

    router, requests = make_router(script)
    got: list = []
    result = stream(router, got)
    assert result.key_index == 1 and got == ["ok"]
    # key 0 is cooling down: the next call goes to key 1 directly (round robin from last)
    got2: list = []
    stream(router, got2)
    assert [r.headers["Authorization"] for r in requests][-1].endswith("BBBB")
    assert router.status().healthy_keys == 1


def test_chat_stream_broken_stream_falls_back_to_chat_with_reset():
    def script(idx, req, reqs):
        body = json.loads(req.content)
        if body.get("stream"):
            return sse("par", "tial", done=False)  # no [DONE]
        return httpx.Response(200, json={"choices": [{"message": {"content": "Penuh"}}]})

    router, requests = make_router(script)
    got: list = []
    result = stream(router, got)
    assert result.text == "Penuh"
    assert got == ["par", "tial", None]  # reset sentinel exactly once, after the deltas
    assert [json.loads(r.content).get("stream") for r in requests] == [True, None]


def test_chat_stream_malformed_json_after_delta_falls_back_to_chat():
    def script(idx, req, reqs):
        if json.loads(req.content).get("stream"):
            return httpx.Response(
                200,
                content=b'data: {"choices":[{"delta":{"content":"a"}}]}\n\ndata: {oops\n\n',
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": "Penuh"}}]})

    router, _ = make_router(script)
    got: list = []
    assert stream(router, got).text == "Penuh"
    assert got == ["a", None]


def test_chat_stream_all_stream_attempts_fail_falls_back_to_chat():
    def script(idx, req, reqs):
        if json.loads(req.content).get("stream"):
            return httpx.Response(404)
        return httpx.Response(200, json={"choices": [{"message": {"content": "Biasa"}}]})

    router, _ = make_router(script)
    got: list = []
    assert stream(router, got).text == "Biasa"
    assert got == [None]


def test_chat_stream_on_delta_error_falls_back_to_chat():
    def script(idx, req, reqs):
        if json.loads(req.content).get("stream"):
            return sse("a", "b")
        return httpx.Response(200, json={"choices": [{"message": {"content": "Biasa"}}]})

    router, _ = make_router(script)
    calls: list = []

    async def on_delta(x):
        calls.append(x)
        if x == "a":
            raise RuntimeError("boom")

    result = run(router.chat_stream([{"role": "user", "content": "hi"}], on_delta))
    assert result.text == "Biasa" and calls == ["a", None]
