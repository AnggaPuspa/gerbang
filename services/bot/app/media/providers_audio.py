"""Speech-to-text providers for the audio chain.

Groq: https://console.groq.com/docs/speech-to-text (multipart file, model,
response_format=json, reply {"text": ...}). Mistral:
https://docs.mistral.ai/api/endpoint/audio/transcriptions (multipart file, model).
Audio bytes and transcripts are never logged.
"""
from __future__ import annotations

from typing import Any

import httpx

from app.ai.openrouter import AIUnavailable
from app.media.chain import ProviderFailed
from app.media.providers import retry_after_seconds


class OpenRouterAudio:
    """Reuses the capture transcriber (OpenRouter whisper) unchanged."""

    def __init__(self, transcriber: Any) -> None:
        self._transcriber = transcriber

    @property
    def configured(self) -> bool:
        return bool(getattr(self._transcriber, "configured", False))

    async def transcribe(self, audio: bytes, *, filename: str, content_type: str) -> str:
        try:
            return await self._transcriber.transcribe(
                audio, filename=filename, content_type=content_type
            )
        except AIUnavailable:
            raise ProviderFailed(None) from None


class MultipartAudio:
    """OpenAI-style ``/audio/transcriptions`` call shared by Groq and Mistral."""

    def __init__(
        self, api_key: str, base_url: str, model: str, *,
        extra: dict[str, str] | None = None,
        timeout: float = 45.0, http: httpx.AsyncClient | None = None,
    ) -> None:
        self._key = api_key
        self._url = base_url.rstrip("/") + "/audio/transcriptions"
        self._model = model
        self._extra = dict(extra or {})
        self._timeout = timeout
        self._http = http

    @property
    def configured(self) -> bool:
        return bool(self._key and self._model)

    async def transcribe(self, audio: bytes, *, filename: str, content_type: str) -> str:
        resp = await self._post(audio, filename, content_type)
        if resp.status_code != 200:
            raise ProviderFailed(resp.status_code, retry_after_seconds(resp))
        return _text(resp)

    async def _post(self, audio: bytes, filename: str, content_type: str) -> httpx.Response:
        kwargs: dict[str, Any] = {
            "headers": {"Authorization": f"Bearer {self._key}"},
            "files": {"file": (filename, bytes(audio), content_type)},
            "data": {"model": self._model, **self._extra},
            "timeout": self._timeout,
        }
        if self._http is not None:
            return await self._http.post(self._url, **kwargs)
        async with httpx.AsyncClient() as client:
            return await client.post(self._url, **kwargs)


def _text(resp: httpx.Response) -> str:
    """The JSON ``text`` field. A malformed body is a failure, not silence."""
    try:
        text = resp.json()["text"]
    except (ValueError, KeyError, TypeError):
        raise ProviderFailed(resp.status_code) from None
    if not isinstance(text, str):
        raise ProviderFailed(resp.status_code)
    return text.strip()


def groq_audio(settings: Any, *, http: httpx.AsyncClient | None = None) -> MultipartAudio:
    m = settings.media
    return MultipartAudio(
        settings.groq_api_key, settings.groq_base_url, m.groq_audio_model,
        extra={"response_format": "json"}, timeout=float(m.timeout_seconds), http=http,
    )


def mistral_audio(settings: Any, *, http: httpx.AsyncClient | None = None) -> MultipartAudio:
    m = settings.media
    return MultipartAudio(
        m.mistral_api_key, m.mistral_base_url, m.mistral_audio_model,
        timeout=float(m.timeout_seconds), http=http,
    )
