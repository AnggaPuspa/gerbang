"""Vision providers: plain chat-completions, never a `tools` key, no history."""
from __future__ import annotations

import base64
from typing import Any, Sequence

import httpx

from app.ai.openrouter import AIUnavailable
from app.media.chain import ProviderFailed
from app.media.prompts import user_text

MAX_COMPLETION_TOKENS = 700


def build_messages(system: str, caption: str | None, data_url: str) -> list[dict[str, Any]]:
    return [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": user_text(caption)},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        },
    ]


def retry_after_seconds(resp: httpx.Response) -> float | None:
    try:
        return float(resp.headers.get("retry-after", ""))
    except ValueError:
        return None


def message_content(resp: httpx.Response) -> str:
    """Only ``choices[0].message.content``; anything else counts as empty."""
    try:
        content = resp.json()["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        return ""
    return content if isinstance(content, str) else ""


class ChatCompletionsVision:
    """OpenAI-compatible vision call shared by Groq and Mistral."""

    def __init__(
        self, api_key: str, base_url: str, model: str, *,
        timeout: float = 45.0, http: httpx.AsyncClient | None = None,
    ) -> None:
        self._key = api_key
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._timeout = timeout
        self._http = http

    @property
    def configured(self) -> bool:
        return bool(self._key and self._model)

    async def read(
        self, image: bytes, *, mime: str, caption: str | None, system: str
    ) -> str:
        data_url = "data:%s;base64,%s" % (mime, base64.b64encode(image).decode("ascii"))
        try:
            body = {
                "model": self._model,
                "messages": build_messages(system, caption, data_url),
                "temperature": 0.1,
                "max_completion_tokens": MAX_COMPLETION_TOKENS,
            }
            resp = await self._post(body)
        finally:
            del data_url
        if resp.status_code != 200:
            raise ProviderFailed(resp.status_code, retry_after_seconds(resp))
        return message_content(resp)

    async def _post(self, body: dict[str, Any]) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._key}"}
        if self._http is not None:
            return await self._http.post(
                self._url, headers=headers, json=body, timeout=self._timeout
            )
        async with httpx.AsyncClient() as client:
            return await client.post(
                self._url, headers=headers, json=body, timeout=self._timeout
            )


def groq_vision(settings: Any, *, http: httpx.AsyncClient | None = None) -> ChatCompletionsVision:
    m = settings.media
    return ChatCompletionsVision(
        settings.groq_api_key, settings.groq_base_url, m.groq_vision_model,
        timeout=float(m.timeout_seconds), http=http,
    )


class OpenRouterVision:
    """Wraps the shared router; its key rotation counts as one attempt."""

    def __init__(self, router: Any, models: Sequence[str], *, timeout: float = 45.0) -> None:
        self._router = router
        self._models = tuple(models)
        self._timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self._models) and bool(getattr(self._router, "configured", False))

    async def read(
        self, image: bytes, *, mime: str, caption: str | None, system: str
    ) -> str:
        data_url = "data:%s;base64,%s" % (mime, base64.b64encode(image).decode("ascii"))
        try:
            messages = build_messages(system, caption, data_url)
            result = await self._router.chat(
                messages, temperature=0.1, max_tokens=MAX_COMPLETION_TOKENS,
                models=self._models, timeout=self._timeout,
            )
        except AIUnavailable:
            raise ProviderFailed(None) from None
        finally:
            del data_url
        return result.text
