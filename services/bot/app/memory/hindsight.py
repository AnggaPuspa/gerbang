"""Hindsight client with optional bank allowlist and discovery.

Read calls: ``GET /health``, ``GET /v1/default/banks``,
``POST .../memories/recall`` (a read), ``POST .../reflect`` (a read that
returns a synthesized answer), ``GET .../memories/list`` and
``GET .../operations``. ``HindsightReader`` has no retain, delete, update or
retry method. The only write is ``HindsightWriter.retain``, which appends one
item and never sends a ``document_id``, so it cannot replace a document.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable
from urllib.parse import quote

import httpx

from app.config import PROFILE_BANK, Settings

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 20.0
DEFAULT_BANK_CACHE_TTL_SECONDS = 300.0
BANK_LIST_LIMIT = 100
_BANK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class HindsightError(Exception):
    """Hindsight is unreachable or returned an unusable response."""


class BankNotAllowed(Exception):
    """The bank is not readable under the current allowlist."""

    def __init__(self, bank_id: str) -> None:
        self.bank_id = bank_id
        super().__init__("bank not allowed")


class BankNotFound(HindsightError):
    """The bank does not exist (HTTP 404)."""

    def __init__(self, bank_id: str) -> None:
        self.bank_id = bank_id
        super().__init__("bank not found")


@dataclass(frozen=True)
class Fact:
    id: str
    text: str
    document_id: str | None = None
    context: str | None = None
    tags: tuple[str, ...] = ()
    score: float | None = None


@dataclass(frozen=True)
class Operation:
    id: str
    status: str
    task_type: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    error_message: str | None = None


def is_valid_bank_id(bank_id: str) -> bool:
    return bool(bank_id) and _BANK_ID_RE.match(bank_id) is not None


def _score(raw: dict[str, Any]) -> float | None:
    scores = raw.get("scores")
    if isinstance(scores, dict):
        for key in ("final", "reranker", "semantic"):
            value = scores.get(key)
            if isinstance(value, (int, float)):
                return float(value)
    value = raw.get("score")
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _fact(raw: dict[str, Any]) -> Fact:
    tags = raw.get("tags") or ()
    document_id = raw.get("document_id")
    context = raw.get("context")
    return Fact(
        id=str(raw.get("id", "")),
        text=str(raw.get("text") or ""),
        document_id=str(document_id) if document_id else None,
        context=str(context) if context else None,
        tags=tuple(str(t) for t in tags),
        score=_score(raw),
    )


def _operation(raw: dict[str, Any]) -> Operation:
    return Operation(
        id=str(raw.get("id", "")),
        status=str(raw.get("status", "")),
        task_type=raw.get("task_type"),
        created_at=raw.get("created_at"),
        updated_at=raw.get("updated_at"),
        error_message=raw.get("error_message"),
    )


def _bank_ids_from_payload(data: Any) -> list[str]:
    """Extract bank ids from ``{banks: [...]}``, ``{items: [...]}`` or a list."""
    rows: Any = data
    if isinstance(data, dict):
        rows = data.get("banks")
        if rows is None:
            rows = data.get("items")
    if not isinstance(rows, list):
        raise HindsightError("unexpected response shape")
    ids: list[str] = []
    seen: set[str] = set()
    for row in rows:
        bank_id = ""
        if isinstance(row, str):
            bank_id = row.strip()
        elif isinstance(row, dict):
            raw = row.get("bank_id") or row.get("id") or row.get("name") or ""
            bank_id = str(raw).strip()
        if not is_valid_bank_id(bank_id) or bank_id in seen:
            continue
        seen.add(bank_id)
        ids.append(bank_id)
    return ids


class HindsightReader:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        read_banks: Iterable[str],
        *,
        auto_discover: bool = False,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        client: httpx.AsyncClient | None = None,
        bank_cache_ttl: float = DEFAULT_BANK_CACHE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._auto_discover = bool(auto_discover)
        self._read_banks = frozenset(b for b in read_banks if is_valid_bank_id(b))
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._headers = headers
        self._bank_cache_ttl = max(0.0, float(bank_cache_ttl))
        self._clock = clock
        self._banks_cache: tuple[str, ...] | None = None
        self._banks_cached_at = 0.0

    @classmethod
    def from_settings(cls, settings: Settings) -> "HindsightReader":
        return cls(
            settings.hindsight_api_base_url,
            settings.hindsight_api_tenant_api_key,
            settings.hindsight_read_banks,
            auto_discover=settings.hindsight_auto_banks,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    @property
    def auto_discover(self) -> bool:
        return self._auto_discover

    def fallback_banks(self) -> tuple[str, ...]:
        """Banks to use when discovery is unavailable and the cache is empty."""
        if self._read_banks:
            banks = list(self._read_banks)
            if PROFILE_BANK not in banks:
                banks.insert(0, PROFILE_BANK)
            return tuple(banks)
        return (PROFILE_BANK,)

    def assert_bank_allowed(self, bank_id: str) -> None:
        if not is_valid_bank_id(bank_id):
            raise BankNotAllowed(bank_id)
        if self._auto_discover:
            return
        if bank_id == PROFILE_BANK or bank_id in self._read_banks:
            return
        raise BankNotAllowed(bank_id)

    def _filter_banks(self, bank_ids: Iterable[str]) -> tuple[str, ...]:
        out: list[str] = []
        seen: set[str] = set()
        for bank_id in bank_ids:
            if bank_id in seen or not is_valid_bank_id(bank_id):
                continue
            try:
                self.assert_bank_allowed(bank_id)
            except BankNotAllowed:
                continue
            seen.add(bank_id)
            out.append(bank_id)
        return tuple(out)

    def _bank_url(self, bank_id: str, suffix: str) -> str:
        return f"{self._base_url}/v1/default/banks/{quote(bank_id, safe='')}/{suffix}"

    async def _json(
        self,
        method: str,
        url: str,
        *,
        missing_bank: str | None = None,
        **kwargs: Any,
    ) -> Any:
        try:
            response = await self._client.request(
                method, url, headers=self._headers, **kwargs
            )
            if missing_bank is not None and response.status_code == 404:
                raise BankNotFound(missing_bank)
            response.raise_for_status()
            return response.json()
        except BankNotFound:
            raise
        except httpx.HTTPStatusError as exc:
            raise HindsightError(f"HTTP {exc.response.status_code}") from None
        except (httpx.HTTPError, ValueError) as exc:
            raise HindsightError(type(exc).__name__) from None

    async def health(self) -> bool:
        """True when ``GET /health`` returns 200. Never raises."""
        try:
            response = await self._client.get(f"{self._base_url}/health")
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    async def _fetch_bank_ids(self) -> tuple[str, ...]:
        ids: list[str] = []
        offset = 0
        while True:
            data = await self._json(
                "GET",
                f"{self._base_url}/v1/default/banks",
                params={"limit": BANK_LIST_LIMIT, "offset": offset},
            )
            page = _bank_ids_from_payload(data)
            ids.extend(page)
            total = data.get("total") if isinstance(data, dict) else None
            offset += BANK_LIST_LIMIT
            if not page or (isinstance(total, int) and offset >= total):
                break
            if not isinstance(total, int) and len(page) < BANK_LIST_LIMIT:
                break
            if offset >= 1000:
                break
        # Preserve discovery order while dropping duplicates across pages.
        return tuple(dict.fromkeys(ids))

    discovery_degraded = False  # True when the last discovery failed and only the fallback list is known

    @property
    def cached_banks(self) -> tuple[str, ...] | None:
        """Readable banks from the last successful discovery, or None. No network."""
        if self._banks_cache is None:
            return None
        return self._filter_banks(self._banks_cache)

    async def discover_banks(self, *, force: bool = False) -> tuple[str, ...]:
        """Return readable banks, using a short TTL cache.

        On discovery failure, a stale cache is reused. If there is no cache,
        ``fallback_banks()`` is returned so ``/ask`` can still run.
        """
        now = self._clock()
        if (
            not force
            and self._banks_cache is not None
            and (now - self._banks_cached_at) < self._bank_cache_ttl
        ):
            return self._filter_banks(self._banks_cache)

        try:
            discovered = await self._fetch_bank_ids()
        except HindsightError as exc:
            logger.warning("bank discovery failed (%s)", type(exc).__name__)
            if self._banks_cache is not None:
                return self._filter_banks(self._banks_cache)
            self.discovery_degraded = True
            return self._filter_banks(self.fallback_banks())

        self._banks_cache = discovered
        self.discovery_degraded = False
        self._banks_cached_at = now
        return self._filter_banks(discovered)

    async def recall(self, bank_id: str, query: str, max_tokens: int = 2048) -> list[Fact]:
        self.assert_bank_allowed(bank_id)
        try:
            data = await self._json(
                "POST",
                self._bank_url(bank_id, "memories/recall"),
                missing_bank=bank_id,
                json={"query": query, "max_tokens": max_tokens},
            )
        except BankNotFound:
            logger.info("skipping missing Hindsight bank %s", bank_id)
            return []
        return [_fact(r) for r in _items(data, "results") if str(r.get("text") or "").strip()]

    async def reflect(self, bank_id: str, query: str, budget: str = "low") -> str:
        """Ask Hindsight to reflect on a bank and return the answer text."""
        self.assert_bank_allowed(bank_id)
        data = await self._json(
            "POST",
            self._bank_url(bank_id, "reflect"),
            missing_bank=bank_id,
            json={"query": query, "budget": budget},
        )
        if isinstance(data, dict):
            for key in ("text", "answer"):
                value = data.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        raise HindsightError("unexpected response shape")

    async def mental_models(self, bank_id: str, limit: int = 10) -> list[dict[str, Any]]:
        """Pre-synthesised mental models of a bank (no LLM call). Read only."""
        self.assert_bank_allowed(bank_id)
        try:
            data = await self._json(
                "GET",
                self._bank_url(bank_id, "mental-models"),
                missing_bank=bank_id,
                params={"detail": "content", "limit": limit},
            )
        except BankNotFound:
            return []
        return [m for m in _items(data, "items") if isinstance(m, dict)]

    async def recent_documents(self, bank_id: str, limit: int = 8) -> list[dict[str, Any]]:
        """Newest documents first (``updated_at`` descending). Read only."""
        self.assert_bank_allowed(bank_id)
        try:
            data = await self._json(
                "GET",
                self._bank_url(bank_id, "documents"),
                missing_bank=bank_id,
                params={"limit": limit, "offset": 0},
            )
        except BankNotFound:
            return []
        return [d for d in _items(data, "items") if isinstance(d, dict)]

    async def document_text(self, bank_id: str, document_id: str) -> str:
        """Original text of one document, or an empty string."""
        self.assert_bank_allowed(bank_id)
        try:
            data = await self._json(
                "GET",
                self._bank_url(bank_id, f"documents/{quote(document_id, safe='')}"),
                missing_bank=bank_id,
            )
        except BankNotFound:
            return ""
        text = data.get("original_text") if isinstance(data, dict) else None
        return text if isinstance(text, str) else ""

    async def list_memories(self, bank_id: str, limit: int, offset: int) -> list[Fact]:
        self.assert_bank_allowed(bank_id)
        try:
            data = await self._json(
                "GET",
                self._bank_url(bank_id, "memories/list"),
                missing_bank=bank_id,
                params={"limit": limit, "offset": offset},
            )
        except BankNotFound:
            logger.info("skipping missing Hindsight bank %s", bank_id)
            return []
        return [_fact(r) for r in _items(data, "items")]

    async def operations(
        self, bank_id: str, status: str | None = None, limit: int = 100
    ) -> list[Operation]:
        self.assert_bank_allowed(bank_id)
        params: dict[str, Any] = {"limit": limit}
        if status:
            params["status"] = status
        try:
            data = await self._json(
                "GET",
                self._bank_url(bank_id, "operations"),
                missing_bank=bank_id,
                params=params,
            )
        except BankNotFound:
            logger.info("skipping missing Hindsight bank %s", bank_id)
            return []
        return [_operation(r) for r in _items(data, "operations")]


def _items(data: Any, key: str) -> list[dict[str, Any]]:
    """Extract a list of dicts from ``{key: [...]}`` or a bare list."""
    if isinstance(data, dict):
        data = data.get(key)
    if not isinstance(data, list):
        raise HindsightError("unexpected response shape")
    return [r for r in data if isinstance(r, dict)]

RETAIN_MAX_CHARS = 4000
RETAIN_CONTEXT_MAX_CHARS = 200
RETAIN_TAG = "agent"
class HindsightWriter:
    """Append-only retain, sharing the reader client, base URL, key and discovery."""
    def __init__(self, reader: HindsightReader) -> None:
        self._reader = reader
    async def retain(self, bank_id: str, content: str, context: str | None = None) -> str:
        """Append one memory item. Returns the operation id or ``"accepted"``."""
        text = (content or "").strip()
        if not (1 <= len(text) <= RETAIN_MAX_CHARS):
            raise ValueError("content length out of range")
        if not is_valid_bank_id(bank_id):
            raise BankNotAllowed(bank_id)
        banks = await self._reader.discover_banks()
        if bank_id not in banks:
            raise BankNotAllowed(bank_id)
        item: dict[str, Any] = {
            "content": text,
            "update_mode": "append",
            "tags": [RETAIN_TAG],
        }
        ctx = (context or "").strip()[:RETAIN_CONTEXT_MAX_CHARS]
        if ctx:
            item["context"] = ctx
        data = await self._reader._json(
            "POST",
            self._reader._bank_url(bank_id, "memories"),
            missing_bank=bank_id,
            json={"items": [item], "async": True},
        )
        if isinstance(data, dict):
            op = data.get("operation_id")
            if op:
                return str(op)
        return "accepted"
