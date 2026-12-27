"""Minimal async client for the Hindsight HTTP API (v1.4.0) with 429/5xx backoff."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

import httpx

from app import __version__
from app.config import FORBIDDEN_BANKS, FORBIDDEN_TAGS

log = logging.getLogger("bridge.hindsight")

SleepFn = Callable[[float], Awaitable[None]]


class HindsightError(Exception):
    """A request failed and retrying the same request will not help."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class HindsightTransientError(HindsightError):
    """429, 5xx or a network error that persisted through every retry."""


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after", "").strip()
    try:
        return max(0.0, float(value)) if value else None
    except ValueError:
        return None  # HTTP-date form; fall back to exponential backoff


def _describe(response: httpx.Response) -> str:
    body = response.text.strip().replace("\n", " ")
    return f"HTTP {response.status_code}: {body[:200]}" if body else f"HTTP {response.status_code}"


class HindsightClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 30.0,
        max_retries: int = 6,
        backoff_base: float = 2.0,
        backoff_max: float = 120.0,
        sleep: SleepFn = asyncio.sleep,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not base_url or not api_key:
            raise ValueError("Hindsight base URL and API key are required")
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self._sleep = sleep
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "User-Agent": f"drive-hindsight-bridge/{__version__}",
            },
            timeout=timeout,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    def backoff_delay(self, attempt: int, retry_after: float | None = None) -> float:
        delay = self.backoff_base * (2**attempt)
        if retry_after is not None:
            delay = max(delay, retry_after)
        return min(delay, self.backoff_max)

    async def _request(
        self, method: str, url: str, *, json: Any = None, ok_statuses: tuple[int, ...] = ()
    ) -> httpx.Response:
        last_problem = "no attempt made"
        for attempt in range(self.max_retries + 1):
            retry_after: float | None = None
            try:
                response = await self._http.request(method, url, json=json)
            except httpx.TransportError as exc:
                last_problem = f"network error: {type(exc).__name__}"
            else:
                status = response.status_code
                if status < 400 or status in ok_statuses:
                    return response
                if status != 429 and status < 500:
                    raise HindsightError(f"{method} {url} failed: {_describe(response)}", status)
                retry_after = _retry_after(response)
                last_problem = _describe(response)
            if attempt == self.max_retries:
                break
            delay = self.backoff_delay(attempt, retry_after)
            log.warning(
                "Hindsight %s %s: %s; retry %d/%d in %.1fs",
                method,
                url,
                last_problem,
                attempt + 1,
                self.max_retries,
                delay,
            )
            await self._sleep(delay)
        raise HindsightTransientError(
            f"{method} {url} failed after {self.max_retries + 1} attempts: {last_problem}"
        )

    async def retain(
        self,
        *,
        bank_id: str,
        document_id: str,
        content: str,
        tags: list[str],
        context: str,
        timestamp: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Upsert one document asynchronously (``update_mode=replace`` by document_id)."""
        if bank_id in FORBIDDEN_BANKS:
            raise HindsightError(f"bank {bank_id!r} is never an ingest target")
        item: dict[str, Any] = {
            "content": content,
            "document_id": document_id,
            "context": context,
            "tags": [t for t in tags if t not in FORBIDDEN_TAGS],
            "update_mode": "replace",
        }
        if timestamp:
            item["timestamp"] = timestamp
        if metadata:
            item["metadata"] = metadata
        response = await self._request(
            "POST",
            f"/v1/default/banks/{quote(bank_id, safe='')}/memories",
            json={"items": [item], "async": True},
        )
        try:
            return response.json()
        except ValueError:
            return {}

    async def delete_document(self, *, bank_id: str, document_id: str) -> bool:
        """Delete a document and its memories. Returns False when it was already gone."""
        response = await self._request(
            "DELETE",
            f"/v1/default/banks/{quote(bank_id, safe='')}/documents/{quote(document_id, safe='')}",
            ok_statuses=(404,),
        )
        return response.status_code != 404
