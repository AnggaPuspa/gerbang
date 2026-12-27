"""Vision providers and MediaWorker with httpx.MockTransport fakes."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from types import SimpleNamespace

import httpx

from app.ai.openrouter import AIUnavailable
from app.config import Settings
from app.media.chain import ProviderCooldowns
from app.media.config import MediaSettings
from app.media.service import MediaWorker, build_worker
from tests.upload_helpers import JPEG, arun

REPLY = "DESKRIPSI: Foto kucing\nTEKS: halo\nNAMA: Kucing Lucu"


def settings(**env):
    base = {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_ALLOWED_USER_ID": "1",
            "GROQ_API_KEY": "groq-key-1", **env}
    return Settings.from_env(base)


def ok(text=REPLY):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


class FakeRouter:
    configured = True

    def __init__(self, text=REPLY, fail=False):
        self.text, self.fail, self.calls = text, fail, []

    async def chat(self, messages, **kw):
        self.calls.append((messages, kw))
        if self.fail:
            raise AIUnavailable("x")
        return SimpleNamespace(text=self.text, model="m", key_index=0)


def make(s, handler, router=None):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    router = router or FakeRouter()
    return build_worker(s, router, http), router, http


@arun
async def test_groq_success_request_shape():
    seen = []

    def handler(req):
        seen.append(req)
        return ok()

    w, router, http = make(settings(), handler)
    r = await w.read_image(JPEG, "image/jpeg", "caption-x")
    assert (r.description, r.visible_text, r.name) == ("Foto kucing", "halo", "kucing-lucu")
    (req,) = seen
    assert str(req.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer groq-key-1"
    body = json.loads(req.content)
    assert "tools" not in body and "tool_choice" not in body
    assert body["model"] == "qwen/qwen3.8-27b"
    assert body["max_completion_tokens"] == 700
    parts = body["messages"][1]["content"]
    url = next(p for p in parts if p["type"] == "image_url")["image_url"]["url"]
    assert url == "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()
    assert "caption-x" in parts[0]["text"] and len(body["messages"]) == 2
    assert router.calls == []
    await http.aclose()


@arun
async def test_groq_failures_fall_to_openrouter():
    for resp in (httpx.Response(413), httpx.Response(429, headers={"retry-after": "3"}),
                 httpx.Response(500), httpx.Response(200, json={"choices": []})):
        w, router, http = make(settings(), lambda req, r=resp: r)
        assert (await w.read_image(JPEG, "image/jpeg")).name == "kucing-lucu"
        assert len(router.calls) == 1
        await http.aclose()


@arun
async def test_groq_timeout_falls_to_openrouter():
    def handler(req):
        raise httpx.ReadTimeout("t")

    w, router, http = make(settings(), handler)
    assert await w.read_image(JPEG, "image/jpeg") is not None
    assert len(router.calls) == 1
    await http.aclose()


@arun
async def test_openrouter_request_has_no_tools():
    w, router, http = make(settings(), lambda req: httpx.Response(500))
    await w.read_image(JPEG, "image/jpeg")
    (messages, kw), = router.calls
    assert "tools" not in kw and kw["models"] == ("nvidia/nemotron-3.5-super-vl:free",)
    assert [m["role"] for m in messages] == ["system", "user"]
    await http.aclose()


@arun
async def test_all_fail_returns_none():
    w, _, http = make(settings(), lambda req: httpx.Response(500), FakeRouter(fail=True))
    assert await w.read_image(JPEG, "image/jpeg") is None
    await http.aclose()


@arun
async def test_auth_failure_cooldown_skips_provider_next_time():
    n = []

    def handler(req):
        n.append(1)
        return httpx.Response(402)

    w, router, http = make(settings(), handler)
    await w.read_image(JPEG, "image/jpeg")
    await w.read_image(JPEG, "image/jpeg")
    assert len(n) == 1 and len(router.calls) == 2
    await http.aclose()


@arun
async def test_missing_groq_key_skipped_and_one_request_each():
    n = []
    w, router, http = make(settings(GROQ_API_KEY=""), lambda req: n.append(1) or ok())
    await w.read_image(JPEG, "image/jpeg")
    assert n == [] and len(router.calls) == 1
    await http.aclose()


@arun
async def test_mistral_only_with_key():
    hits = []

    def handler(req):
        hits.append((str(req.url), json.loads(req.content)))
        return ok()

    chain = {"MEDIA_VISION_CHAIN": "mistral"}
    w, _, http = make(settings(**chain), handler)
    assert not w.configured
    assert await w.read_image(JPEG, "image/jpeg") is None and hits == []
    w, _, http2 = make(settings(MISTRAL_API_KEY="mk-1", **chain), handler)
    assert w.configured
    assert await w.read_image(JPEG, "image/jpeg") is not None
    url, body = hits[0]
    assert url == "https://api.mistral.ai/v1/chat/completions"
    assert body["model"] == "mistral-small-latest" and "tools" not in body
    await http.aclose(); await http2.aclose()


def test_disabled_worker_is_none():
    assert build_worker(settings(MEDIA_WORKER_ENABLED="false"), FakeRouter()) is None


@arun
async def test_think_block_stripped_and_think_only_moves_on():
    w, router, http = make(settings(), lambda req: ok("<think>x</think>" + REPLY))
    assert (await w.read_image(JPEG, "image/jpeg")).description == "Foto kucing"
    w, router, http = make(settings(), lambda req: ok("<think>only</think>"))
    await w.read_image(JPEG, "image/jpeg")
    assert len(router.calls) == 1
    await http.aclose()


@arun
async def test_single_flight_semaphore():
    state = {"cur": 0, "max": 0}

    class Slow:
        configured = True

        async def read(self, data, **kw):
            state["cur"] += 1
            state["max"] = max(state["max"], state["cur"])
            await asyncio.sleep(0.01)
            state["cur"] -= 1
            return REPLY

    s = settings()
    w = MediaWorker(s, {"groq": Slow()})
    await asyncio.gather(*(w.read_image(JPEG, "image/jpeg") for _ in range(4)))
    assert state["max"] == 1


@arun
async def test_no_secrets_or_content_in_logs(caplog):
    caplog.set_level(logging.DEBUG)
    w, _, http = make(settings(), lambda req: httpx.Response(500), FakeRouter(fail=True))
    await w.read_image(JPEG, "image/jpeg", "caption-super-secret")
    b64 = base64.b64encode(JPEG).decode()
    for bad in ("groq-key-1", "caption-super-secret", b64):
        assert bad not in caplog.text
    assert "provider=groq" in caplog.text and "status=500" in caplog.text
    await http.aclose()


def test_media_settings_default_chain_used():
    assert MediaSettings().vision_chain == ("groq", "openrouter")
