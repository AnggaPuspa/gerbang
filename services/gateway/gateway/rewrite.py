"""Rewrites of upstream responses to initialize and tools/list, in JSON bodies and SSE streams."""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from gateway.config import Settings, instructions_for
from gateway.jsonrpc import id_key
from gateway.policy import filter_tools
from gateway.sse import SSEParser, event_data, replace_data

Targets = dict[str, str]  # id_key -> "initialize" | "tools/list"


class RewriteError(Exception):
    """A restricted tools/list response could not be positively rewritten. Callers must fail closed."""


def _strict_tools(targets: Targets, restricted: bool) -> bool:
    return restricted and "tools/list" in targets.values()


def rewrite_one(settings: Settings, restricted: bool, targets: Targets, msg: Any,
                seen: set[str] | None = None, extra_tools: list[Any] | None = None) -> bool:
    """Rewrite one response message in place. Returns True when it was changed.

    Raises RewriteError when a restricted tools/list answer is not a well-formed tool list."""
    if not isinstance(msg, dict) or "id" not in msg:
        return False
    kind = targets.get(id_key(msg["id"]))
    if kind == "tools/list" and restricted:
        if "error" in msg and "result" not in msg:
            if seen is not None:
                seen.add(id_key(msg["id"]))
            return False
        result = msg.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
            raise RewriteError("tools/list result is not a tool list")
        result["tools"] = filter_tools(settings, result["tools"]) + list(extra_tools or [])
        if seen is not None:
            seen.add(id_key(msg["id"]))
        return True
    if not isinstance(msg.get("result"), dict):
        return False
    result = msg["result"]
    if kind == "initialize":
        current = result.get("instructions")
        empty = not isinstance(current, str) or not current.strip()
        if empty or settings.mcp_instructions_mode == "override":
            result["instructions"] = instructions_for(settings)
            return True
    return False


def rewrite_payload(settings: Settings, restricted: bool, targets: Targets, data: Any,
                    seen: set[str] | None = None, extra_tools: list[Any] | None = None) -> bool:
    items = data if isinstance(data, list) else [data]
    changed = False
    for item in items:
        changed = rewrite_one(settings, restricted, targets, item, seen, extra_tools) or changed
    return changed


def rewrite_json_body(settings: Settings, restricted: bool, targets: Targets, body: bytes,
                      complete: bool = True, extra_tools: list[Any] | None = None) -> bytes:
    """Rewrite a JSON body. For restricted tools/list requests an unparseable body, or (when `complete`)
    a body without an answer to every tools/list request, raises RewriteError."""
    strict = _strict_tools(targets, restricted)
    try:
        data = json.loads(body)
    except ValueError:
        if strict:
            raise RewriteError("tools/list body is not JSON") from None
        return body
    seen: set[str] = set()
    changed = rewrite_payload(settings, restricted, targets, data, seen, extra_tools)
    if strict and complete and not {k for k, v in targets.items() if v == "tools/list"} <= seen:
        raise RewriteError("tools/list answer missing")
    if changed:
        return json.dumps(data, separators=(",", ":")).encode()
    return body


async def rewrite_sse(
    settings: Settings, restricted: bool, targets: Targets, chunks: AsyncIterator[bytes],
    extra_tools: list[Any] | None = None,
) -> AsyncIterator[bytes]:
    """Yield each complete event as soon as it arrives; only matching responses are changed."""
    parser = SSEParser()
    try:
        async for chunk in chunks:
            for raw in parser.feed(chunk):
                yield _rewrite_event(settings, restricted, targets, raw, extra_tools)
        tail = parser.rest()
        if tail:
            yield _rewrite_event(settings, restricted, targets, tail, extra_tools)
    except RewriteError:
        return  # fail closed: drop the offending event and end the stream


def _rewrite_event(settings: Settings, restricted: bool, targets: Targets, raw: bytes,
                   extra_tools: list[Any] | None = None) -> bytes:
    payload = event_data(raw)
    if payload is None:
        return raw
    try:
        data = json.loads(payload)
    except ValueError:
        if _strict_tools(targets, restricted):
            raise RewriteError("tools/list event is not JSON") from None
        return raw
    if rewrite_payload(settings, restricted, targets, data, None, extra_tools):
        return replace_data(raw, json.dumps(data, separators=(",", ":")))
    return raw
