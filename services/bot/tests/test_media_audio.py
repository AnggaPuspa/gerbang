"""Audio providers and MediaWorker.transcribe (chain order, multipart shape, cooldowns)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx

from app.ai.openrouter import AIUnavailable
from app.media.chain import ProviderFailed
from app.media.config import MediaSettings
from app.media.providers_audio import OpenRouterAudio, groq_audio, mistral_audio
from app.media.service import MediaWorker, build_worker

AUDIO = b"OggS-voice-bytes"


class Scripted:
    def __init__(self, *replies, configured=True):
        self.replies, self.configured, self.calls = list(replies), configured, []

    async def transcribe(self, audio, *, filename, content_type):
        self.calls.append((len(audio), filename, content_type))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def worker(openrouter=None, groq=None, mistral=None, **media):
    audio = {"openrouter": openrouter or Scripted("x"), "groq": groq or Scripted("y")}
    if mistral is not None:
        audio["mistral"] = mistral
    return MediaWorker(SimpleNamespace(media=MediaSettings(**media)), {}, audio=audio)


def run(w, data=AUDIO):
    return asyncio.run(w.transcribe(data, "voice.ogg", "audio/ogg"))


def settings(**media):
    return SimpleNamespace(
        groq_api_key="gk", groq_base_url="https://groq.test/openai/v1",
        media=MediaSettings(mistral_api_key="mk", mistral_base_url="https://mistral.test/v1", **media),
    )


def test_first_provider_wins_and_second_untouched():
    groq = Scripted("never")
    assert run(worker(Scripted(" halo dunia "), groq)) == "halo dunia"
    assert groq.calls == []


def test_openrouter_fails_then_groq_answers():
    groq = Scripted("dari groq")
    assert run(worker(Scripted(ProviderFailed(500)), groq)) == "dari groq"
    assert groq.calls == [(len(AUDIO), "voice.ogg", "audio/ogg")]


def test_empty_answer_means_no_speech_and_stops_the_chain():
    groq = Scripted("never")
    assert run(worker(Scripted("   "), groq)) == ""
    assert groq.calls == []


def test_all_failed_returns_none():
    assert run(worker(Scripted(ProviderFailed(500)), Scripted(ProviderFailed(429)))) is None


def test_unconfigured_provider_is_skipped():
    primary = Scripted("x", configured=False)
    assert run(worker(primary, Scripted("ok"))) == "ok"
    assert primary.calls == []


def test_auth_error_cools_down_provider_for_next_media():
    w = worker(Scripted(ProviderFailed(401), "never"), Scripted("a", "b"))
    assert run(w) == "a"
    assert run(w) == "b"  # openrouter is cooling down, not retried
    assert w._audio["openrouter"].calls == [(len(AUDIO), "voice.ogg", "audio/ogg")]


def test_mistral_is_used_only_when_in_chain_and_configured():
    mistral = Scripted("dari mistral")
    w = worker(Scripted(ProviderFailed(500)), Scripted(ProviderFailed(500)), mistral,
               audio_chain=("openrouter", "groq", "mistral"))
    assert run(w) == "dari mistral"
    skipped = Scripted("x", configured=False)
    w = worker(Scripted(ProviderFailed(500)), Scripted(ProviderFailed(500)), skipped,
               audio_chain=("openrouter", "groq", "mistral"))
    assert run(w) is None and skipped.calls == []


def test_build_worker_mistral_audio_needs_key():
    s = SimpleNamespace(
        groq_api_key="", groq_base_url="https://g/v1", media=MediaSettings(),
    )
    w = build_worker(s, SimpleNamespace(configured=False), transcriber=None)
    assert not w._audio["mistral"].configured and not w._audio["groq"].configured
    assert not w._audio["openrouter"].configured
    assert mistral_audio(settings()).configured


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_groq_multipart_shape_and_no_tools():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = request.content
        return httpx.Response(200, json={"text": " simpan foto tadi "})

    async def go():
        async with _client(handler) as http:
            return await groq_audio(settings(), http=http).transcribe(
                AUDIO, filename="voice.ogg", content_type="audio/ogg"
            )

    assert asyncio.run(go()) == "simpan foto tadi"
    body = seen["body"]
    assert seen["url"] == "https://groq.test/openai/v1/audio/transcriptions"
    assert seen["auth"] == "Bearer gk"
    assert b'name="model"' in body and b"whisper-large-v3-turbo" in body
    assert b'name="response_format"' in body and b"json" in body
    assert b'name="file"; filename="voice.ogg"' in body and AUDIO in body
    assert b"tools" not in body and b"language" not in body


def test_mistral_multipart_uses_voxtral_model():
    seen = {}

    def handler(request):
        seen["url"], seen["body"] = str(request.url), request.content
        return httpx.Response(200, json={"text": "ok"})

    async def go():
        async with _client(handler) as http:
            return await mistral_audio(settings(), http=http).transcribe(
                AUDIO, filename="a.mp3", content_type="audio/mpeg"
            )

    assert asyncio.run(go()) == "ok"
    assert seen["url"] == "https://mistral.test/v1/audio/transcriptions"
    assert b"voxtral-mini-latest" in seen["body"] and b'filename="a.mp3"' in seen["body"]


def _status(status, headers=None, content=None, json=None):
    async def go():
        def handler(request):
            return httpx.Response(status, headers=headers, content=content, json=json)

        async with _client(handler) as http:
            try:
                return await groq_audio(settings(), http=http).transcribe(
                    AUDIO, filename="v.ogg", content_type="audio/ogg"
                )
            except ProviderFailed as exc:
                return exc

    return asyncio.run(go())


def test_http_errors_become_provider_failed_with_retry_after():
    exc = _status(429, headers={"retry-after": "7"}, json={})
    assert isinstance(exc, ProviderFailed) and exc.status == 429 and exc.retry_after == 7.0
    assert _status(401, json={}).status == 401


def test_malformed_body_is_a_failure_not_silence():
    assert _status(200, content=b"not json").status == 200
    assert _status(200, json={"nope": 1}).status == 200
    assert _status(200, json={"text": 5}).status == 200


def test_openrouter_audio_wraps_transcriber_and_maps_unavailable():
    class T:
        configured = True

        async def transcribe(self, audio, *, filename, content_type):
            raise AIUnavailable()

    try:
        asyncio.run(OpenRouterAudio(T()).transcribe(AUDIO, filename="a", content_type="b"))
    except ProviderFailed as exc:
        assert exc.status is None
    else:
        raise AssertionError("expected ProviderFailed")
    assert OpenRouterAudio(T()).configured and not OpenRouterAudio(None).configured
