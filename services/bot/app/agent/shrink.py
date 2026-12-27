"""Pure helper that makes a chat request smaller for one retry on a fallback provider.

Used only after a fallback answered HTTP 413 or a size/token error. The primary
provider is never shrunk. Inputs are never mutated.
"""
from __future__ import annotations

import copy
from typing import Any

SYSTEM_CAP = 6000
TEXT_CAP = 2000
TOOL_RESULT_CAP = 1500
TOOL_DESC_CAP = 80
MARK = "\n[dipersingkat]"


def _cap(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + MARK


def _shrink_content(content: Any, limit: int) -> Any:
    """Cap text and drop image parts. Returns a new value."""
    if isinstance(content, str):
        return _cap(content, limit)
    if isinstance(content, list):
        parts: list[Any] = []
        for part in content:
            if isinstance(part, dict):
                kind = part.get("type")
                if kind == "image_url":
                    continue
                if kind == "text" and isinstance(part.get("text"), str):
                    parts.append({**part, "text": _cap(part["text"], limit)})
                    continue
            parts.append(copy.deepcopy(part))
        if parts and all(isinstance(p, dict) and p.get("type") == "text" for p in parts):
            return "\n".join(p["text"] for p in parts)
        return parts or ""
    return copy.deepcopy(content)


def _strip_descriptions(schema: Any) -> Any:
    if isinstance(schema, dict):
        return {
            k: _strip_descriptions(v)
            for k, v in schema.items()
            if not (k == "description" and isinstance(v, str))
        }
    if isinstance(schema, list):
        return [_strip_descriptions(v) for v in schema]
    return schema


def _shrink_tools(tools: list[dict] | None) -> list[dict] | None:
    if not tools:
        return tools
    out: list[dict] = []
    for t in tools:
        t2 = copy.deepcopy(t)
        fn = t2.get("function")
        if isinstance(fn, dict):
            if isinstance(fn.get("description"), str):
                fn["description"] = _cap(fn["description"], TOOL_DESC_CAP).replace(MARK, "")
            if "parameters" in fn:
                fn["parameters"] = _strip_descriptions(fn["parameters"])
        out.append(t2)
    return out


def _tail_start(messages: list[dict]) -> int:
    """Index where the kept tail begins: the last user turn and what follows it."""
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") == "user":
            return i
    return max(0, len(messages) - 1)


def shrink_request(
    messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | None]:
    """Return a smaller ``(messages, tools)``.

    Keeps the system prompt (capped), the latest user turn and everything after it
    (the assistant tool_calls and their tool results, so pairs stay valid), drops
    older history, strips image parts and caps long text. Tool descriptions are
    shortened but every tool stays available.
    """
    start = _tail_start(messages)
    system = [m for m in messages[:start] if m.get("role") == "system"][:1]
    kept = system + list(messages[start:])
    out: list[dict[str, Any]] = []
    for m in kept:
        role = m.get("role")
        limit = SYSTEM_CAP if role == "system" else (
            TOOL_RESULT_CAP if role == "tool" else TEXT_CAP
        )
        m2 = {k: copy.deepcopy(v) for k, v in m.items() if k != "content"}
        if "content" in m:
            m2["content"] = _shrink_content(m["content"], limit)
        out.append(m2)
    return out, _shrink_tools(tools)


def is_size_error(status: int, body_text: str) -> bool:
    """True for HTTP 413 or an error body that says the request is too large."""
    if status == 413:
        return True
    if status not in (400, 422, 429):
        return False
    low = body_text.lower()
    return any(
        marker in low
        for marker in (
            "request too large",
            "context_length_exceeded",
            "maximum context length",
            "too many tokens",
            "tokens per minute",
            "reduce the length",
        )
    )
