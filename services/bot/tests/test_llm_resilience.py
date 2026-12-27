"""Per-provider timeouts, optional providers, provider order, shrunk 413 retry."""
from __future__ import annotations

import copy
import json
import logging

import httpx
import pytest

from app.agent.config import AgentConfig, ProviderSpec
from app.agent.llm import AgentUnavailable, LlmClient
from app.agent.shrink import is_size_error, shrink_request
from app.config import ConfigError, Settings
from app.logging_setup import collect_secrets
from tests.test_agent_llm_examples import Clock, ok

BASE = {"TELEGRAM_BOT_TOKEN": "tg-token-xyz", "TELEGRAM_ALLOWED_USER_ID": "42"}
HOST = {"nim": "nim.test", "openrouter": "or.test", "deepseek": "ds.test", "groq": "groq.test"}


def env(**extra):
    return {**BASE, **extra}


def specs(*names, nim_timeout=120.0, fb=45.0):
    return tuple(
        ProviderSpec(
            n, f"https://{HOST[n]}/v1", f"sk-{n}-SECRET", f"{n}-model", True,
            nim_timeout if n == "nim" else fb,
        )
        for n in names
    )


class Rig:
    def __init__(self, names, handlers, **kw):
        self.calls: list[tuple[str, dict, dict]] = []
        self.clock = Clock()
        inv = {v: k for k, v in HOST.items()}

        def handler(req: httpx.Request) -> httpx.Response:
            name = inv[req.url.host]
            self.calls.append((name, json.loads(req.content), req.extensions["timeout"]))
            h = handlers[name]
            if isinstance(h, list):
                h = h.pop(0) if len(h) > 1 else h[0]
            if isinstance(h, Exception):
                raise h
            return h

        self.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.client = LlmClient(
            AgentConfig(provider_specs=specs(*names, **kw)), http=self.http, clock=self.clock
        )

    async def complete(self, messages, tools=None, span=100):
        return await self.client.complete(messages, tools, deadline=self.clock.t + span)


TOOLS = [
    {"type": "function", "function": {"name": f"t{i}", "description": "d" * 300,
     "parameters": {"type": "object", "properties": {"a": {"type": "string", "description": "x" * 200}}}}}
    for i in range(5)
]
HISTORY = [{"role": "system", "content": "sys"}] + [
    {"role": "user" if i % 2 == 0 else "assistant", "content": f"msg{i} " + "w" * 500}
    for i in range(10)
] + [{"role": "user", "content": "terbaru"}]


# ------------------------------------------------------------------ settings
def test_defaults_and_bounds():
    s = Settings.from_env(env())
    assert (s.agent_nim_timeout_seconds, s.agent_fallback_timeout_seconds) == (120, 45)
    assert s.agent_provider_order == ("llm", "nim", "openrouter", "deepseek", "gemini", "groq")
    assert s.deepseek_base_url == "https://api.deepseek.com"
    for var, val in (("AGENT_NIM_TIMEOUT_SECONDS", "5"), ("AGENT_NIM_TIMEOUT_SECONDS", "601"),
                     ("AGENT_FALLBACK_TIMEOUT_SECONDS", "4")):
        with pytest.raises(ConfigError) as e:
            Settings.from_env(env(**{var: val}))
        assert var in str(e.value)


def test_nim_timeout_configurable_not_capped_at_45():
    cfg = AgentConfig.from_settings(Settings.from_env(env(
        NVIDIA_API_KEY="k", NVIDIA_MODEL="nim-test-model", AGENT_NIM_TIMEOUT_SECONDS="200", AGENT_FALLBACK_TIMEOUT_SECONDS="30")))
    by = {p.name: p for p in cfg.providers()}
    assert by["nim"].timeout == 200 and by["groq"].timeout == 30


@pytest.mark.parametrize("bad", ["nim,bogus", "nim,nim", "nim;groq"])
def test_invalid_provider_order_names_only_variable(bad):
    with pytest.raises(ConfigError) as e:
        Settings.from_env(env(AGENT_PROVIDER_ORDER=bad))
    assert "AGENT_PROVIDER_ORDER" in str(e.value)
    assert "bogus" not in str(e.value)


def test_order_and_optional_providers_skipped_when_unconfigured():
    s = Settings.from_env(env(
        NVIDIA_API_KEY="k", NVIDIA_MODEL="nim-test-model", GROQ_API_KEY="g", GROQ_MODEL="gm", AGENT_PROVIDER_ORDER="groq,nim"))
    cfg = AgentConfig.from_settings(s)
    assert [p.name for p in cfg.providers()] == ["groq", "nim"]
    s = Settings.from_env(env(NVIDIA_API_KEY="k", NVIDIA_MODEL="nim-test-model", GROQ_API_KEY="g", GROQ_MODEL="gm"))
    assert [p.name for p in AgentConfig.from_settings(s).usable_providers()] == ["nim", "groq"]


def test_optional_provider_before_groq_when_configured():
    s = Settings.from_env(env(
        NVIDIA_API_KEY="k", NVIDIA_MODEL="nim-test-model", GROQ_API_KEY="g", GROQ_MODEL="gm", DEEPSEEK_API_KEY="d",
        DEEPSEEK_MODEL="dm", OPENROUTER_API_KEY="x", OPENROUTER_API_KEYS="or-key",
        AGENT_OPENROUTER_MODEL="orm"))
    cfg = AgentConfig.from_settings(s)
    assert [p.name for p in cfg.usable_providers()] == ["nim", "openrouter", "deepseek", "groq"]
    assert cfg.providers()[2].api_key == "or-key"


def test_secrets_include_deepseek():
    s = Settings.from_env(env(DEEPSEEK_API_KEY="ds-SECRET-1"))
    assert "ds-SECRET-1" in collect_secrets(s)
    assert "ds-SECRET-1" not in repr(s)


# ------------------------------------------------------------------ client
async def test_nim_timeout_applied_and_bounded_by_deadline():
    r = Rig(["nim"], {"nim": ok()}, nim_timeout=200.0)
    await r.complete([{"role": "user", "content": "hi"}], span=1000)
    await r.complete([{"role": "user", "content": "hi"}], span=30)
    assert r.calls[0][2]["read"] == 200
    assert r.calls[1][2]["read"] == 30
    assert r.calls[1][2]["connect"] == 10


async def test_nim_timeout_then_413_then_shrunk_retry_succeeds():
    r = Rig(
        ["nim", "groq"],
        {"nim": httpx.ReadTimeout("t"),
         "groq": [httpx.Response(413, text="Request too large sk-groq-SECRET"), ok("from groq")]},
    )
    before = copy.deepcopy((HISTORY, TOOLS))
    reply = await r.complete(HISTORY, TOOLS)
    assert reply.content == "from groq"
    names = [c[0] for c in r.calls]
    assert names == ["nim", "groq", "groq"]
    nim_body, first, second = r.calls[0][1], r.calls[1][1], r.calls[2][1]
    assert len(nim_body["messages"]) == len(HISTORY) and len(nim_body["tools"]) == len(TOOLS)
    assert first["messages"] == nim_body["messages"] and first["tools"] == TOOLS
    assert len(json.dumps(second)) < len(json.dumps(first)) / 2
    assert second["messages"][-1]["content"] == "terbaru"
    assert (HISTORY, TOOLS) == before


async def test_shrink_retry_once_then_next_provider():
    r = Rig(
        ["nim", "openrouter", "groq"],
        {"nim": httpx.Response(500), "openrouter": httpx.Response(413),
         "groq": ok("g")},
    )
    reply = await r.complete(HISTORY, TOOLS)
    assert reply.provider == "groq"
    assert [c[0] for c in r.calls] == ["nim", "openrouter", "openrouter", "groq"]


async def test_primary_never_shrunk():
    r = Rig(["nim"], {"nim": httpx.Response(413, text="request too large")})
    with pytest.raises(AgentUnavailable):
        await r.complete(HISTORY, TOOLS)
    assert len(r.calls) == 1


async def test_context_length_body_triggers_shrink():
    body = '{"error":{"code":"context_length_exceeded"}}'
    r = Rig(["groq"], {"groq": [httpx.Response(400, text=body), ok("fine")]})
    assert (await r.complete(HISTORY, TOOLS)).content == "fine"
    assert len(r.calls) == 2


async def test_plain_400_not_retried():
    r = Rig(["groq"], {"groq": httpx.Response(400, text="bad")})
    with pytest.raises(AgentUnavailable):
        await r.complete(HISTORY, TOOLS)
    assert len(r.calls) == 1


async def test_logs_have_no_secrets_or_content(caplog):
    caplog.set_level(logging.DEBUG)
    r = Rig(["nim", "groq"], {"nim": httpx.ReadTimeout("sk-nim-SECRET"),
                              "groq": httpx.Response(413, text="sk-groq-SECRET terbaru")})
    with pytest.raises(AgentUnavailable) as e:
        await r.complete(HISTORY, TOOLS)
    text = caplog.text + str(e.value)
    for bad in ("SECRET", "terbaru", "Bearer", "msg1"):
        assert bad not in text


# ------------------------------------------------------------------ shrink
def test_shrink_non_mutating_and_strips_images():
    msgs = [
        {"role": "system", "content": "s" * 9000},
        {"role": "user", "content": "old"},
        {"role": "user", "content": [
            {"type": "text", "text": "lihat " + "z" * 5000},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]},
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": "1", "type": "function", "function": {"name": "t0", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "1", "content": "r" * 9000},
    ]
    before = copy.deepcopy((msgs, TOOLS))
    out, tools = shrink_request(msgs, TOOLS)
    assert (msgs, TOOLS) == before
    assert [m["role"] for m in out] == ["system", "user", "assistant", "tool"]
    assert out[1]["content"].startswith("lihat") and "image" not in json.dumps(out)
    assert len(out[0]["content"]) < 6100 and len(out[3]["content"]) < 1600
    assert out[2]["tool_calls"] == msgs[3]["tool_calls"]
    assert len(tools) == len(TOOLS) and len(tools[0]["function"]["description"]) <= 80
    assert "description" not in json.dumps(tools[0]["function"]["parameters"])


def test_shrink_without_tools_and_is_size_error():
    out, tools = shrink_request([{"role": "user", "content": "hi"}], None)
    assert out == [{"role": "user", "content": "hi"}] and tools is None
    assert is_size_error(413, "") and not is_size_error(500, "request too large")
    assert is_size_error(429, "Tokens per minute (TPM) limit")
    assert not is_size_error(400, "nope")


# pytest-asyncio is not installed: run each async test in its own event loop.
import asyncio  # noqa: E402
import functools  # noqa: E402


def _sync(fn):
    @functools.wraps(fn)
    def run(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))

    return run


for _name, _fn in list(globals().items()):
    if _name.startswith("test_") and asyncio.iscoroutinefunction(_fn):
        globals()[_name] = _sync(_fn)
