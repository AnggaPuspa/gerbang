"""Minimal MCP client over Streamable HTTP (JSON-RPC 2.0), httpx only.

Nothing here logs or exposes the token, tool arguments or tool results.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

log = logging.getLogger(__name__)

PROTOCOL_VERSION = "2025-06-18"
MAX_TOOLS = 200
MAX_PAGES = 50
NON_TEXT_NOTE = "[konten non-teks dilewati]"
_ERR_CUT = 200


class McpUnavailable(Exception):
    """Server unreachable, bad reply, or HTTP failure."""


class McpAuthError(Exception):
    """Server answered 401 or 403."""


class McpError(Exception):
    """JSON-RPC error object returned by the server."""


@dataclass(frozen=True)
class McpTool:
    name: str
    description: str
    input_schema: dict = field(default_factory=dict)
    read_only: bool | None = None
    destructive: bool | None = None


@dataclass(frozen=True)
class McpResult:
    text: str
    is_error: bool


class _SessionGone(Exception):
    """404 on a request that carried a session id (internal)."""


class McpClient:
    def __init__(
        self,
        url: str,
        token: str = "",
        *,
        http: httpx.AsyncClient,
        max_bytes: int = 262_144,
        timeout: float = 20.0,
    ) -> None:
        self._url = url
        self._token = token or ""
        self._http = http
        self._max_bytes = max_bytes
        self._timeout = timeout
        self._lock = asyncio.Lock()
        self._initialized = False
        self._session_id: str | None = None
        self._protocol: str | None = None
        self._gen = 0
        self._next_id = 0

    def __repr__(self) -> str:  # never show url or token
        return f"McpClient(initialized={self._initialized})"

    @property
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def protocol_version(self) -> str | None:
        return self._protocol

    # ------------------------------------------------------------ public API

    async def list_tools(self) -> list[McpTool]:
        tools: list[McpTool] = []
        cursor: str | None = None
        seen: set[str] = set()
        for _ in range(MAX_PAGES):
            params: dict = {"cursor": cursor} if cursor else {}
            result = await self._call("tools/list", params, retry_on_network=True)
            items = result.get("tools") if isinstance(result, dict) else None
            for raw in items if isinstance(items, list) else []:
                tool = _parse_tool(raw)
                if tool is not None:
                    tools.append(tool)
                if len(tools) >= MAX_TOOLS:
                    return tools
            nxt = result.get("nextCursor") if isinstance(result, dict) else None
            if not isinstance(nxt, str) or not nxt or nxt in seen:
                break
            seen.add(nxt)
            cursor = nxt
        return tools

    async def call_tool(
        self, name: str, arguments: dict, *, retry_on_network: bool
    ) -> McpResult:
        result = await self._call(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            retry_on_network=retry_on_network,
        )
        return _parse_result(result)

    async def aclose(self) -> None:
        sid = self._session_id
        if sid:
            try:
                headers = self._headers(with_session=True)
                await self._http.request(
                    "DELETE", self._url, headers=headers, timeout=self._timeout
                )
            except Exception as exc:  # noqa: BLE001 - best effort
                log.info("mcp close failed: %s", type(exc).__name__)
        self._initialized = False
        self._session_id = None
        self._protocol = None
        self._gen += 1

    # --------------------------------------------------------------- session

    async def _ensure_init(self) -> int:
        async with self._lock:
            if not self._initialized:
                await self._initialize()
            return self._gen

    async def _initialize(self) -> None:
        params = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "gerbang-bot", "version": "1"},
        }
        self._session_id = None
        self._protocol = None
        obj, headers = await self._post(
            self._rpc_body("initialize", params), expect_id=self._next_id,
            with_session=False,
        )
        result = _extract_result(obj)
        sid = headers.get("mcp-session-id")
        proto = result.get("protocolVersion") if isinstance(result, dict) else None
        self._session_id = sid or None
        self._protocol = proto if isinstance(proto, str) and proto else PROTOCOL_VERSION
        await self._post(
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            expect_id=None,
            with_session=True,
        )
        self._initialized = True
        self._gen += 1

    def _drop(self, gen: int) -> None:
        if self._gen == gen:
            self._initialized = False
            self._session_id = None
            self._protocol = None
            self._gen += 1

    # ------------------------------------------------------------------- rpc

    def _rpc_body(self, method: str, params: dict) -> dict:
        self._next_id += 1
        return {"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params}

    async def _call(self, method: str, params: dict, *, retry_on_network: bool) -> Any:
        reinit_used = False
        net_used = False
        while True:
            gen = self._gen
            try:
                gen = await self._ensure_init()
                body = self._rpc_body(method, params)
                obj, _ = await self._post(
                    body, expect_id=body["id"], with_session=True
                )
                return _extract_result(obj)
            except _SessionGone:
                self._drop(gen)
                if reinit_used:
                    raise McpUnavailable("session lost") from None
                reinit_used = True
                log.info("mcp session expired, re-initializing")
            except httpx.HTTPError as exc:
                log.warning("mcp network error: %s", type(exc).__name__)
                self._drop(gen)
                if not retry_on_network or net_used:
                    raise McpUnavailable("network error") from None
                net_used = True

    def _headers(self, *, with_session: bool) -> dict[str, str]:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._token:
            h["Authorization"] = f"Bearer {self._token}"
        if with_session:
            if self._session_id:
                h["Mcp-Session-Id"] = self._session_id
            if self._protocol:
                h["MCP-Protocol-Version"] = self._protocol
        return h

    async def _post(
        self, body: dict, *, expect_id: int | None, with_session: bool
    ) -> tuple[Any, httpx.Headers]:
        """POST one message. Returns (matching JSON-RPC object or None, headers)."""
        sent_session = bool(with_session and self._session_id)
        headers = self._headers(with_session=with_session)
        async with self._http.stream(
            "POST", self._url, json=body, headers=headers, timeout=self._timeout
        ) as resp:
            status = resp.status_code
            if status in (401, 403):
                raise McpAuthError(f"HTTP {status}")
            if status == 404 and sent_session:
                raise _SessionGone()
            if status >= 400:
                log.warning("mcp http status %s", status)
                raise McpUnavailable(f"HTTP {status}")
            if expect_id is None:
                if status not in (200, 202, 204):
                    raise McpUnavailable(f"HTTP {status}")
                return None, resp.headers
            ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype == "text/event-stream":
                obj = await self._read_sse(resp, expect_id)
            elif ctype == "application/json":
                obj = await self._read_json(resp, expect_id)
            else:
                raise McpUnavailable("unexpected content type")
            return obj, resp.headers

    async def _read_json(self, resp: httpx.Response, expect_id: int) -> dict:
        buf = bytearray()
        async for chunk in resp.aiter_bytes():
            buf += chunk
            if len(buf) > self._max_bytes:
                raise McpUnavailable("reply too large")
        try:
            data = json.loads(bytes(buf).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise McpUnavailable("bad reply") from None
        for item in data if isinstance(data, list) else [data]:
            if _matches(item, expect_id):
                return item
        raise McpUnavailable("bad reply")

    async def _read_sse(self, resp: httpx.Response, expect_id: int) -> dict:
        total = 0
        pending = b""
        data_lines: list[bytes] = []

        def dispatch() -> dict | None:
            if not data_lines:
                return None
            raw = b"\n".join(data_lines)
            data_lines.clear()
            try:
                msg = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return None
            for item in msg if isinstance(msg, list) else [msg]:
                if _matches(item, expect_id):
                    return item
            return None

        async for chunk in resp.aiter_bytes():
            total += len(chunk)
            if total > self._max_bytes:
                raise McpUnavailable("reply too large")
            pending += chunk
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                line = line.rstrip(b"\r")
                if not line:
                    found = dispatch()
                    if found is not None:
                        return found
                elif line.startswith(b":"):
                    continue
                elif line.startswith(b"data:"):
                    payload = line[5:]
                    if payload.startswith(b" "):
                        payload = payload[1:]
                    data_lines.append(payload)
                # id:, event:, retry: and unknown fields are ignored
        if pending.startswith(b"data:"):
            payload = pending.rstrip(b"\r")[5:]
            data_lines.append(payload[1:] if payload.startswith(b" ") else payload)
        found = dispatch()
        if found is not None:
            return found
        raise McpUnavailable("no reply in stream")


# ------------------------------------------------------------------ helpers

def _matches(item: Any, expect_id: int) -> bool:
    return (
        isinstance(item, dict)
        and item.get("id") == expect_id
        and ("result" in item or "error" in item)
    )


def _extract_result(obj: Any) -> Any:
    if not isinstance(obj, dict):
        raise McpUnavailable("bad reply")
    err = obj.get("error")
    if err is not None:
        msg = err.get("message") if isinstance(err, dict) else None
        raise McpError(str(msg if msg is not None else "error")[:_ERR_CUT])
    result = obj.get("result")
    return result if result is not None else {}


def _parse_tool(raw: Any) -> McpTool | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not raw["name"]:
        return None
    desc = raw.get("description")
    schema = raw.get("inputSchema")
    ann = raw.get("annotations")
    hint = ann.get("readOnlyHint") if isinstance(ann, dict) else None
    dhint = ann.get("destructiveHint") if isinstance(ann, dict) else None
    return McpTool(
        name=raw["name"],
        description=desc if isinstance(desc, str) else "",
        input_schema=schema if isinstance(schema, dict) else {},
        read_only=hint if isinstance(hint, bool) else None,
        destructive=dhint if isinstance(dhint, bool) else None,
    )


def _parse_result(result: Any) -> McpResult:
    if not isinstance(result, dict):
        return McpResult("", False)
    parts: list[str] = []
    content = result.get("content")
    for block in content if isinstance(content, list) else []:
        if (
            isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ):
            parts.append(block["text"])
        else:
            parts.append(NON_TEXT_NOTE)
    return McpResult("\n".join(parts), result.get("isError") is True)
