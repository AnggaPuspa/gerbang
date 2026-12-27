"""Example tests for app/agent/llm.py using httpx.MockTransport (no network)."""
from __future__ import annotations

import asyncio
import copy
import functools
import json
import logging

import httpx
import pytest

from app.agent.config import AgentConfig, ProviderSpec
from app.agent.limiter import RateLimiter
from app.agent.llm import AgentTimeout, AgentUnavailable, LlmClient, LlmReply, ToolCall

KEYS = {"nim": "sk-nim-SECRET", "gemini": "sk-gem-SECRET", "groq": "sk-groq-SECRET"}
HOSTS = {"nim": "nim.test", "gemini": "gem.test", "groq": "groq.test"}


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def make_config(**kw) -> AgentConfig:
    specs = (
        ProviderSpec("nim", "https://nim.test/v1", KEYS["nim"], "nim-model", True),
        ProviderSpec("gemini", "https://gem.test/v1", KEYS["gemini"], "gem-model", True),
        ProviderSpec("groq", "https://groq.test/v1", KEYS["groq"], "groq-model", False),
    )
    return AgentConfig(provider_specs=specs, **kw)


def ok(content="hi", tool_calls=None, **extra):
    msg = {"role": "assistant", "content": content}
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    msg.update(extra)
    return httpx.Response(200, json={"choices": [{"message": msg}]})


class Env:
    def __init__(self, handlers, config=None, limiter=None):
        self.calls: list[tuple[str, dict, httpx.Request]] = []
        self.handlers = handlers
        self.clock = Clock()

        def handler(req: httpx.Request) -> httpx.Response:
            host = req.url.host
            name = next(k for k, v in HOSTS.items() if v == host)
            body = json.loads(req.content)
            self.calls.append((name, body, req))
            h = self.handlers[name]
            if isinstance(h, list):
                h = h.pop(0) if len(h) > 1 else h[0]
            if isinstance(h, Exception):
                raise h
            return h(req) if callable(h) else h

        self.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.client = LlmClient(
            config or make_config(),
            http=self.http,
            clock=self.clock,
            limiter=limiter,
        )

    @property
    def order(self):
        return [c[0] for c in self.calls]

    async def complete(self, messages=None, tools=None, **kw):
        kw.setdefault("deadline", self.clock.t + 100)
        return await self.client.complete(
            messages or [{"role": "user", "content": "x"}], tools, **kw
        )

    async def close(self):
        await self.http.aclose()


TOOLS = [{"type": "function", "function": {"name": "t", "parameters": {}}}]


async def test_body_shape_nim_with_tools():
    e = Env({"nim": ok()}, make_config(thinking=True))
    r = await e.complete(tools=TOOLS)
    name, body, req = e.calls[0]
    assert r == LlmReply("hi", (), "nim")
    assert str(req.url) == "https://nim.test/v1/chat/completions"
    assert req.headers["authorization"] == f"Bearer {KEYS['nim']}"
    assert body["model"] == "nim-model"
    assert body["max_tokens"] == 4096 and body["temperature"] == 0.3
    assert body["tools"] == TOOLS and body["tool_choice"] == "auto"
    assert body["chat_template_kwargs"] == {"enable_thinking": True}
    await e.close()


async def test_body_nim_thinking_default_false_and_no_tools():
    e = Env({"nim": ok()})
    await e.complete(tools=[])
    body = e.calls[0][1]
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert "tools" not in body and "tool_choice" not in body
    await e.close()


@pytest.mark.parametrize("first", ["gemini", "groq"])
async def test_body_non_nim_has_no_template_kwargs(first):
    handlers = {"nim": httpx.Response(500), "gemini": httpx.Response(500), "groq": ok()}
    if first == "gemini":
        handlers["gemini"] = ok()
    e = Env(handlers)
    await e.complete(tools=None)
    name, body, _ = e.calls[-1]
    assert name == first
    assert "chat_template_kwargs" not in body
    assert "tools" not in body and "tool_choice" not in body
    await e.close()


async def test_name_stripped_and_input_not_mutated():
    msgs = [
        {"role": "user", "content": "a", "name": "bob"},
        {"role": "tool", "tool_call_id": "1", "content": "r", "name": "tool_x"},
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": "1", "type": "function",
                         "function": {"name": "t", "arguments": "{}"}}]},
    ]
    before = copy.deepcopy(msgs)
    e = Env({"nim": ok()})
    await e.complete(messages=msgs)
    sent = e.calls[0][1]["messages"]
    assert all("name" not in m for m in sent)
    assert sent[2]["tool_calls"][0]["function"]["name"] == "t"
    assert msgs == before
    await e.close()


async def test_tool_call_parsing_string_and_dict_arguments():
    calls = [
        {"id": "c1", "type": "function", "function": {"name": "a", "arguments": '{"x": 1}'}},
        {"id": "c2", "type": "function", "function": {"name": "b", "arguments": {"y": [2]}}},
    ]
    e = Env({"nim": ok(content=None, tool_calls=calls, reasoning_content="think")})
    r = await e.complete()
    assert r.content == ""
    assert r.tool_calls[0] == ToolCall("c1", "a", '{"x": 1}')
    assert r.tool_calls[1].name == "b"
    assert json.loads(r.tool_calls[1].arguments) == {"y": [2]}
    assert isinstance(r.tool_calls[1].arguments, str)
    assert "think" not in repr(r)
    await e.close()


async def test_content_null_without_tool_calls_is_malformed_then_fallback():
    e = Env({"nim": ok(content=None), "gemini": ok("g")})
    r = await e.complete()
    assert r.provider == "gemini" and e.order == ["nim", "gemini"]
    await e.close()


@pytest.mark.parametrize(
    "resp",
    [
        httpx.Response(500),
        httpx.Response(503),
        httpx.Response(408),
        httpx.Response(202),
        httpx.Response(400),
        httpx.Response(422),
        httpx.Response(404),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"nothing": 1}),
        httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": ""}}]}),
        httpx.ConnectError("boom"),
        httpx.ReadTimeout("slow"),
        httpx.ConnectTimeout("slow"),
    ],
)
async def test_failure_goes_to_next_provider(resp):
    e = Env({"nim": resp, "gemini": ok("g")})
    r = await e.complete()
    assert r.provider == "gemini"
    assert e.order == ["nim", "gemini"]
    # no cooldown for these: nim is tried again on the next call
    await e.complete()
    assert e.order == ["nim", "gemini", "nim", "gemini"]
    await e.close()


async def test_429_cooldown_skip_then_recover():
    e = Env(
        {
            "nim": [httpx.Response(429, headers={"retry-after": "30"}), ok("n")],
            "gemini": ok("g"),
        }
    )
    assert (await e.complete()).provider == "gemini"
    assert (await e.complete()).provider == "gemini"
    assert e.order == ["nim", "gemini", "gemini"]
    e.clock.t += 29
    assert (await e.complete()).provider == "gemini"
    e.clock.t += 2
    assert (await e.complete()).provider == "nim"
    await e.close()


@pytest.mark.parametrize(
    "header,expected",
    [(None, 60), ("0", 1), ("9999", 300), ("abc", 60), ("5", 5)],
)
async def test_429_retry_after_default_and_clamp(header, expected):
    headers = {"retry-after": header} if header is not None else {}
    e = Env({"nim": [httpx.Response(429, headers=headers), ok("n")], "gemini": ok("g")})
    await e.complete()
    e.clock.t += expected - 0.5
    assert (await e.complete()).provider == "gemini"
    e.clock.t += 1
    assert (await e.complete()).provider == "nim"
    await e.close()


@pytest.mark.parametrize("status", [401, 403])
async def test_auth_failure_cooldown(status):
    e = Env({"nim": [httpx.Response(status), ok("n")], "gemini": ok("g")},
            make_config(auth_cooldown_seconds=500))
    await e.complete()
    e.clock.t += 499
    assert (await e.complete()).provider == "gemini"
    e.clock.t += 2
    assert (await e.complete()).provider == "nim"
    await e.close()


async def test_vision_filter():
    e = Env({"nim": ok("n"), "gemini": httpx.Response(500), "groq": ok("q")})
    assert (await e.complete(need_vision=True)).provider == "nim"
    e2 = Env({"nim": httpx.Response(500), "gemini": httpx.Response(500), "groq": ok("q")})
    with pytest.raises(AgentUnavailable):
        await e2.complete(need_vision=True)
    assert "groq" not in e2.order  # groq has vision=False
    await e.close()
    await e2.close()


async def test_unusable_providers_filtered():
    specs = (
        ProviderSpec("nim", "https://nim.test/v1", "", "m", True),
        ProviderSpec("gemini", "https://gem.test/v1", "k", "", True),
        ProviderSpec("groq", "https://groq.test/v1", "k", "m", True),
    )
    e = Env({"groq": ok("q")}, AgentConfig(provider_specs=specs))
    assert (await e.complete()).provider == "groq"
    assert e.order == ["groq"]
    await e.close()


async def test_no_usable_provider_raises_unavailable():
    e = Env({}, AgentConfig(provider_specs=()))
    with pytest.raises(AgentUnavailable):
        await e.complete()
    await e.close()


async def test_limiter_refusal_goes_to_next_provider():
    class Refuse:
        waits: list[float] = []

        async def acquire(self, max_wait):
            self.waits.append(max_wait)
            return False

    lim = Refuse()
    e = Env({"nim": ok("n"), "gemini": ok("g")}, limiter=lim)
    r = await e.complete()
    assert r.provider == "gemini" and e.order == ["gemini"]
    assert lim.waits == [15.0]
    await e.close()


async def test_default_limiter_from_rpm_limit():
    e = Env({"nim": ok("n"), "gemini": ok("g")}, make_config(rpm_limit=1))
    assert (await e.complete()).provider == "nim"
    # second call: slot taken, wait of 60 s exceeds the 15 s cap -> gemini
    assert (await e.complete()).provider == "gemini"
    assert isinstance(e.client._limiter, RateLimiter)
    await e.close()


async def test_deadline_exhausted_raises_timeout_without_request():
    e = Env({"nim": ok()})
    with pytest.raises(AgentTimeout):
        await e.complete(deadline=e.clock.t)
    assert e.calls == []
    await e.close()


async def test_request_timeout_is_min_of_45_and_time_left():
    seen: list[dict] = []

    def h(req):
        seen.append(req.extensions["timeout"])
        return ok()

    e = Env({"nim": h})
    await e.complete(deadline=e.clock.t + 100)
    await e.complete(deadline=e.clock.t + 10)
    assert seen[0]["read"] == 45 and seen[1]["read"] == 10
    await e.close()


async def test_deadline_passes_between_providers():
    e = Env({})

    def slow_fail(req):
        e.clock.t += 50
        return httpx.Response(500)

    e.handlers["nim"] = slow_fail
    e.handlers["gemini"] = ok()
    with pytest.raises(AgentTimeout):
        await e.complete(deadline=e.clock.t + 40)
    assert e.order == ["nim"]
    await e.close()


async def test_all_failed_raises_unavailable_without_secrets():
    body_secret = "BODY-SECRET-TEXT"
    e = Env(
        {
            "nim": httpx.Response(429, text=body_secret),
            "gemini": httpx.Response(401, text=body_secret),
            "groq": httpx.ConnectError(f"fail {KEYS['groq']}"),
        }
    )
    with pytest.raises(AgentUnavailable) as ei:
        await e.complete()
    text = str(ei.value)
    assert "nim=429" in text and "gemini=401" in text and "groq=ConnectError" in text
    for s in [*KEYS.values(), body_secret]:
        assert s not in text
    await e.close()


async def test_secrets_not_logged(caplog):
    caplog.set_level(logging.DEBUG)
    e = Env(
        {
            "nim": httpx.Response(500, text="BODY-SECRET"),
            "gemini": httpx.Response(200, json={"choices": [{"message": {"content": ""}}]}),
            "groq": httpx.ConnectError(f"x {KEYS['groq']}"),
        }
    )
    with pytest.raises(AgentUnavailable):
        await e.complete(messages=[{"role": "user", "content": "PRIVATE-USER-TEXT"}])
    # httpx's own INFO request log is outside this module; check ours.
    logs = "\n".join(r.getMessage() for r in caplog.records if r.name == "app.agent.llm")
    assert "provider=nim" in logs and "status=500" in logs and "ConnectError" in logs
    for s in [*KEYS.values(), "BODY-SECRET", "PRIVATE-USER-TEXT", "/chat/completions"]:
        assert s not in logs
    await e.close()


async def test_aclose_closes_owned_client_only():
    e = Env({"nim": ok()})
    await e.client.aclose()  # injected client stays open
    assert not e.http.is_closed
    await e.close()
    own = LlmClient(make_config())
    await own.aclose()
    assert own._http.is_closed


def _sync(fn):
    @functools.wraps(fn)
    def run(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))

    return run


# pytest-asyncio is not installed: run each async test in its own event loop.
for _name, _fn in list(globals().items()):
    if _name.startswith("test_") and asyncio.iscoroutinefunction(_fn):
        globals()[_name] = _sync(_fn)