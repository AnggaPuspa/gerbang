"""Client for the drive MCP upstream. Gateway-originated requests only: nothing from the end client is relayed."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from gateway.breaker import Breaker
from gateway.config import Settings
from gateway.sse import SSEParser, event_data

log = logging.getLogger("gateway.drive")
PROTOCOL_VERSION = "2025-06-18"
REQ_ID = 1
MAX_PAGES = 5


class DriveUnavailable(Exception):
    """The drive upstream could not give a usable answer. The message never carries upstream content."""


def _needs_init(msg: dict[str, Any]) -> bool:
    error = msg.get("error")
    text = str(error.get("message", "")).lower() if isinstance(error, dict) else ""
    return "initializ" in text or "session" in text


class DriveUpstream:
    def __init__(self, settings: Settings, client: httpx.AsyncClient,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.settings, self.client, self.clock = settings, client, clock
        self.breaker = Breaker(settings.drive_upstream_breaker_failures,
                               settings.drive_upstream_breaker_seconds, clock)
        self._sem = asyncio.Semaphore(settings.drive_upstream_max_concurrency)
        self._cache: tuple[float, list[Any]] | None = None

    # ---- public API ----
    async def call_tool(self, name: str, arguments: Any) -> dict[str, Any]:
        """Return {"result": ...} or {"error": ...} exactly as the drive answered."""
        params: dict[str, Any] = {"name": name}
        if arguments is not None:
            params["arguments"] = arguments
        msg = await self._guarded(lambda: self._exchange("tools/call", params))
        return {k: msg[k] for k in ("result", "error") if k in msg}

    def cached_tools(self) -> list[Any] | None:
        """The cached tool list while it is fresh, else None. Never touches the network."""
        if self._cache and self.clock() < self._cache[0]:
            return list(self._cache[1])
        return None

    async def list_tools(self) -> list[Any]:
        now = self.clock()
        if self._cache and now < self._cache[0]:
            return list(self._cache[1])
        try:
            tools = await self._guarded(self._list_all, self.settings.drive_list_timeout)
        except DriveUnavailable:
            self._cache = None
            raise
        if self.settings.drive_list_cache_ttl > 0:
            self._cache = (now + self.settings.drive_list_cache_ttl, tools)
        return list(tools)

    # ---- internals ----
    async def _guarded(self, op: Callable[[], Awaitable[Any]], timeout: float | None = None) -> Any:
        """Breaker, concurrency limit and timeout. The tool list passes the shorter list timeout, which
        also covers the wait for a free slot; calls keep ``drive_upstream_timeout`` for the exchange only."""
        if not self.breaker.allow():  # half-open: allow() lets exactly one caller through per cooldown
            raise DriveUnavailable("circuit open")
        try:
            async with asyncio.timeout(timeout) if timeout else contextlib.nullcontext():
                async with self._sem:
                    async with asyncio.timeout(timeout or self.settings.drive_upstream_timeout):
                        out = await op()
        except DriveUnavailable:
            self.breaker.failure()
            raise
        except (TimeoutError, httpx.HTTPError, ValueError, RecursionError) as exc:
            self.breaker.failure()
            raise DriveUnavailable(type(exc).__name__) from None
        self.breaker.success()
        return out

    def _headers(self, session: str | None) -> dict[str, str]:
        headers = {"content-type": "application/json", "accept": "application/json, text/event-stream",
                   "mcp-protocol-version": PROTOCOL_VERSION, "accept-encoding": "identity",
                   "authorization": f"Bearer {self.settings.drive_upstream_token}"}
        if session:
            headers["mcp-session-id"] = session
        return headers

    async def _post(self, payload: dict[str, Any], session: str | None) -> tuple[bytes, str, str | None]:
        req = self.client.build_request(
            "POST", self.settings.drive_upstream_mcp_url, headers=self._headers(session),
            content=json.dumps(payload).encode(),
            timeout=httpx.Timeout(self.settings.drive_upstream_timeout))
        resp = await self.client.send(req, stream=True)
        try:
            if resp.status_code not in (200, 202):
                log.warning("drive upstream answered status %s", resp.status_code)
                raise DriveUnavailable("status")
            body, limit = b"", self.settings.drive_upstream_max_response_bytes
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > limit:
                    log.warning("drive upstream response exceeds the size cap")
                    raise DriveUnavailable("oversize")
            return body, resp.headers.get("content-type", "").lower(), resp.headers.get("mcp-session-id")
        finally:
            await resp.aclose()
            self.client.cookies.clear()  # never replay a drive Set-Cookie

    @staticmethod
    def _pick(candidates: list[Any]) -> dict[str, Any]:
        for item in candidates:
            if (isinstance(item, dict) and item.get("id") == REQ_ID and not isinstance(item.get("id"), bool)
                    and ("result" in item) != ("error" in item)):
                return item
        raise DriveUnavailable("no answer")

    def _parse(self, body: bytes, ctype: str) -> dict[str, Any]:
        if ctype.startswith("application/json"):
            data = json.loads(body)
            return self._pick(data if isinstance(data, list) else [data])
        if ctype.startswith("text/event-stream"):
            parser = SSEParser(self.settings.drive_upstream_max_response_bytes)
            found: list[Any] = []
            for raw in [*parser.feed(body), parser.rest()]:
                payload = event_data(raw) if raw else None
                if payload:
                    found.append(json.loads(payload))
            return self._pick(found)
        raise DriveUnavailable("content type")

    async def _exchange(self, method: str, params: dict[str, Any], session: str | None = None) -> dict[str, Any]:
        payload = {"jsonrpc": "2.0", "id": REQ_ID, "method": method, "params": params}
        body, ctype, _ = await self._post(payload, session)
        return self._parse(body, ctype)

    async def _initialize(self) -> str | None:
        init = {"jsonrpc": "2.0", "id": REQ_ID, "method": "initialize", "params": {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "gerbang-gateway", "version": "1"}}}
        body, ctype, session = await self._post(init, None)
        if "error" in self._parse(body, ctype):
            raise DriveUnavailable("initialize failed")
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, session)
        return session

    async def _page(self, cursor: str | None, session: str | None) -> dict[str, Any]:
        return await self._exchange("tools/list", {"cursor": cursor} if cursor else {}, session)

    async def _list_all(self) -> list[Any]:
        session: str | None = None
        first = await self._page(None, None)
        if "error" in first and _needs_init(first):
            session = await self._initialize()
            first = await self._page(None, session)
        tools: list[Any] = []
        msg = first
        for page in range(MAX_PAGES):
            result = msg.get("result")
            if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
                raise DriveUnavailable("not a tool list")
            tools += result["tools"]
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor or page == MAX_PAGES - 1:
                break
            msg = await self._page(cursor, session)
        return tools
