"""OpenRouter key rotation, cooldowns and model fallback.

Keys are identified in logs and status only as ``key#<index>``; key values are
never logged or exposed.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Sequence

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)


class AIUnavailable(Exception):
    """No model/key combination produced a response."""


class _StreamBroken(Exception):
    """Stream failed after deltas were delivered; never retried on another model."""


class AINotConfigured(AIUnavailable):
    """OPENROUTER_API_KEYS or OPENROUTER_MODELS is empty."""


@dataclass(frozen=True)
class ChatResult:
    text: str
    model: str
    key_index: int


@dataclass(frozen=True)
class TranscribeResult:
    text: str  # may be empty: no speech detected
    model: str
    key_index: int


@dataclass(frozen=True)
class RouterStatus:
    configured: bool
    models: tuple[str, ...]
    total_keys: int
    healthy_keys: int
    last_success_model: str | None
    last_success_at: float | None  # wall-clock epoch seconds


class OpenRouterRouter:
    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._keys = tuple(settings.openrouter_api_keys)
        self._models = tuple(settings.openrouter_models)
        self._base_url = settings.openrouter_base_url.rstrip("/")
        self._timeout = settings.openrouter_timeout_seconds
        self._rate_cooldown = settings.openrouter_cooldown_rate_limit_seconds
        self._auth_cooldown = settings.openrouter_cooldown_auth_seconds
        self._client = client
        self._clock = clock
        self._cooldown_until: dict[int, float] = {}
        self._last_index = -1
        self._last_model: str | None = None
        self._last_at: float | None = None

    @property
    def configured(self) -> bool:
        return bool(self._keys) and bool(self._models)

    def _healthy(self, index: int) -> bool:
        return self._cooldown_until.get(index, 0.0) <= self._clock()

    def _cool(self, index: int, seconds: float) -> None:
        self._cooldown_until[index] = self._clock() + max(0.0, seconds)

    def status(self) -> RouterStatus:
        healthy = sum(1 for i in range(len(self._keys)) if self._healthy(i))
        return RouterStatus(
            configured=self.configured,
            models=self._models,
            total_keys=len(self._keys),
            healthy_keys=healthy,
            last_success_model=self._last_model,
            last_success_at=self._last_at,
        )

    @staticmethod
    def _retry_after(resp: httpx.Response) -> float:
        try:
            return max(0.0, float(resp.headers.get("Retry-After", "0")))
        except ValueError:
            return 0.0

    @staticmethod
    def _content_to_text(content: Any) -> str | None:
        if isinstance(content, str):
            return content if content.strip() else None
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, str) and item.strip():
                    parts.append(item)
                elif isinstance(item, dict):
                    text = item.get("text") or item.get("content")
                    if isinstance(text, str) and text.strip():
                        parts.append(text)
            joined = "".join(parts).strip()
            return joined or None
        return None

    @classmethod
    def _extract_text(cls, resp: httpx.Response) -> str | None:
        try:
            payload = resp.json()
        except ValueError:
            return None
        if not isinstance(payload, dict) or payload.get("error"):
            return None
        try:
            message = payload["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            return None
        if not isinstance(message, dict):
            return None
        text = cls._content_to_text(message.get("content"))
        if text:
            return text
        for key in ("reasoning", "reasoning_content"):
            fallback = cls._content_to_text(message.get(key))
            if fallback:
                return fallback
        return None

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.3,
        max_tokens: int = 800,
        models: Sequence[str] | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        """Chat completion. ``messages`` may hold content-part lists (vision)."""
        use_timeout = self._timeout if timeout is None else timeout

        async def send(client: httpx.AsyncClient, model: str, idx: int) -> httpx.Response:
            return await client.post(
                f"{self._base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self._keys[idx]}",
                    "Content-Type": "application/json",
                    "X-Title": "gerbang-bot",
                },
                json={
                    "model": model,
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                },
                timeout=use_timeout,
            )

        def parse(resp: httpx.Response) -> str | None:
            return self._extract_text(resp)

        result = await self._run(models, send, parse)
        return ChatResult(text=result[0], model=result[1], key_index=result[2])

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        on_delta: Callable[[str | None], Awaitable[None]],
        *,
        temperature: float = 0.3,
        max_tokens: int = 800,
        models: Sequence[str] | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        """Streaming chat completion (SSE). Returns the same ``ChatResult`` as ``chat``.

        ``on_delta(text)`` is awaited once per non-empty content delta.

        Fallback contract: if streaming fails and the answer is produced by
        ``await self.chat(...)`` instead, ``on_delta(None)`` is awaited exactly
        once first. ``None`` is the reset sentinel: the caller discards what it
        has shown so far (``DraftStreamer.reset()``). Failures before the first
        delta (HTTP errors, empty stream) use the normal key and model fallback
        of ``_run`` and reach ``chat`` only when that is exhausted. A break after
        deltas were delivered goes straight to ``chat``. An error raised by
        ``on_delta`` counts as a stream failure.
        """
        use_timeout = self._timeout if timeout is None else timeout

        async def send(client: httpx.AsyncClient, model: str, idx: int) -> httpx.Response:
            delivered = False
            parts: list[str] = []
            try:
                async with client.stream(
                    "POST",
                    f"{self._base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self._keys[idx]}",
                        "Content-Type": "application/json",
                        "X-Title": "gerbang-bot",
                    },
                    json={
                        "model": model,
                        "messages": messages,
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                        "stream": True,
                    },
                    timeout=use_timeout,
                ) as resp:
                    if resp.status_code != 200:
                        await resp.aread()
                        return httpx.Response(
                            resp.status_code, headers=resp.headers, content=resp.content
                        )
                    done = False
                    async for line in resp.aiter_lines():
                        line = line.strip()
                        if not line.startswith("data:"):
                            continue  # blank lines and ": keep-alive" comments
                        data = line[5:].strip()
                        if data == "[DONE]":
                            done = True
                            break
                        chunk = json.loads(data)
                        if not isinstance(chunk, dict) or chunk.get("error"):
                            raise ValueError("stream error chunk")
                        delta = chunk["choices"][0].get("delta") or {}
                        piece = delta.get("content")
                        if isinstance(piece, str) and piece:
                            parts.append(piece)
                            delivered = True
                            await on_delta(piece)
                    if not done:
                        raise ValueError("stream ended without [DONE]")
            except Exception as exc:
                if delivered:
                    raise _StreamBroken(type(exc).__name__) from exc
                if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
                    raise  # _attempt applies the key cooldown
                logger.warning("OpenRouter stream parse failure (%s)", type(exc).__name__)
                return httpx.Response(200, json={"choices": [{"message": {"content": ""}}]})
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "".join(parts)}}]}
            )

        try:
            result = await self._run(models, send, self._extract_text)
        except AINotConfigured:
            raise
        except (AIUnavailable, _StreamBroken) as exc:
            logger.warning(
                "OpenRouter stream failed (%s), falling back to chat", type(exc).__name__
            )
        else:
            return ChatResult(text=result[0], model=result[1], key_index=result[2])
        try:
            await on_delta(None)
        except Exception as exc:  # noqa: BLE001 - reset is best effort
            logger.warning("stream reset failed (%s)", type(exc).__name__)
        return await self.chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            models=models,
            timeout=timeout,
        )

    async def transcribe(
        self,
        audio: bytes | bytearray,
        *,
        filename: str,
        content_type: str,
        models: Sequence[str],
        language: str | None = None,
        prompt: str | None = None,
        timeout: float | None = None,
    ) -> TranscribeResult:
        """Speech to text via ``/audio/transcriptions``. Empty text is valid."""
        use_timeout = self._timeout if timeout is None else timeout
        data: dict[str, str] = {}
        if language:
            data["language"] = language
        if prompt:
            data["prompt"] = prompt
        payload = bytes(audio)

        async def send(client: httpx.AsyncClient, model: str, idx: int) -> httpx.Response:
            return await client.post(
                f"{self._base_url}/audio/transcriptions",
                headers={
                    "Authorization": f"Bearer {self._keys[idx]}",
                    "X-Title": "gerbang-bot",
                },
                files={"file": (filename, payload, content_type)},
                data={"model": model, **data},
                timeout=use_timeout,
            )

        def parse(resp: httpx.Response) -> str | None:
            try:
                body = resp.json()
            except ValueError:
                return None
            if not isinstance(body, dict) or body.get("error"):
                return None
            text = body.get("text")
            return text.strip() if isinstance(text, str) else None

        result = await self._run(models, send, parse, require_models=True)
        return TranscribeResult(text=result[0], model=result[1], key_index=result[2])

    async def _run(
        self,
        models: Sequence[str] | None,
        send: Callable[[httpx.AsyncClient, str, int], Awaitable[httpx.Response]],
        parse: Callable[[httpx.Response], str | None],
        *,
        require_models: bool = False,
    ) -> tuple[str, str, int]:
        chain = tuple(models) if models is not None else self._models
        if not self._keys or not chain:
            raise AINotConfigured("OpenRouter keys or models are not configured")

        n = len(self._keys)
        start = (self._last_index + 1) % n
        order = [(start + i) % n for i in range(n)]
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient()
        try:
            for model in chain:
                for idx in order:
                    if not self._healthy(idx):
                        continue
                    outcome = await self._attempt(client, model, idx, send, parse)
                    if isinstance(outcome, tuple):
                        return outcome
                    if outcome == "model":
                        break
                    # "key": try next key
        finally:
            if owns_client:
                await client.aclose()
        raise AIUnavailable("all OpenRouter models and keys failed")

    async def _attempt(
        self,
        client: httpx.AsyncClient,
        model: str,
        idx: int,
        send: Callable[[httpx.AsyncClient, str, int], Awaitable[httpx.Response]],
        parse: Callable[[httpx.Response], str | None],
    ) -> tuple[str, str, int] | str:
        """Return (text, model, idx), or "key" (try next key) / "model" (next model)."""
        label = f"key#{idx}"
        try:
            resp = await send(client, model, idx)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            logger.warning(
                "OpenRouter %s model=%s network error (%s)", label, model, type(exc).__name__
            )
            self._cool(idx, self._rate_cooldown)
            return "key"

        code = resp.status_code
        if code == 200:
            text = parse(resp)
            if text is None:
                logger.warning("OpenRouter %s model=%s empty/malformed reply", label, model)
                return "model"
            self._last_index = idx
            self._last_model = model
            self._last_at = time.time()
            return (text, model, idx)
        if code in (401, 402):
            logger.warning("OpenRouter %s model=%s HTTP %d, auth cooldown", label, model, code)
            self._cool(idx, self._auth_cooldown)
            return "key"
        if code == 429:
            logger.warning("OpenRouter %s model=%s HTTP 429, rate-limit cooldown", label, model)
            self._cool(idx, max(float(self._rate_cooldown), self._retry_after(resp)))
            return "key"
        if code >= 500:
            logger.warning("OpenRouter %s model=%s HTTP %d, cooldown", label, model, code)
            self._cool(idx, self._rate_cooldown)
            return "key"
        if code in (400, 404):
            logger.warning("OpenRouter model=%s HTTP %d, skipping model", model, code)
            return "model"
        logger.warning("OpenRouter %s model=%s unexpected HTTP %d", label, model, code)
        return "model"
