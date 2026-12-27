"""One structured audit line per tools/call. Never arguments, results or tokens."""
from __future__ import annotations

import hashlib
import logging
from typing import Any

log = logging.getLogger("gateway.audit")


def tool_field(name: object, known: bool) -> tuple[str, int | None]:
    """The tool name when it is in an allowlist, else a hash prefix and the length (injection-safe)."""
    if known and isinstance(name, str):
        return name, None
    text = name if isinstance(name, str) else repr(type(name).__name__)
    return "denied:" + hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12], len(text)


def record(*, principal: str, client: str, upstream: str, name: object, known: bool,
           result: str, duration_ms: int) -> None:
    tool, length = tool_field(name, known)
    extra: dict[str, object] = {"principal": principal, "client": client, "upstream": upstream,
                                "tool": tool, "result": result, "duration_ms": duration_ms}
    if length is not None:
        extra["tool_len"] = length
    log.info("tools/call", extra=extra)


def record_messages(settings: Any, principal: Any, messages: list[Any], result: str, duration_ms: int) -> None:
    """Audit every tools/call among `messages` with a shared result."""
    from gateway import policy  # local import: policy pulls in config and lms_policy
    from gateway.lms_policy import is_lms_tool

    for index, msg in enumerate(messages):
        if not isinstance(msg, dict) or msg.get("method") != "tools/call":
            continue
        params = msg.get("params")
        name = params.get("name") if isinstance(params, dict) else None
        lms = is_lms_tool(settings, name)
        known = lms or (isinstance(name, str) and policy.tool_allowed(settings, name))
        record(principal=principal.kind, client=principal.label, upstream="drive" if lms else "hindsight", name=name,
               known=known, result=result, duration_ms=duration_ms)
