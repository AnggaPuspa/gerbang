"""Short user-facing note for write tools that succeeded in a turn that later failed.

The session trace (app.agent.trace) is what the chat context keeps. The summaries come from tool result text only (never model text), carry no URLs,
and are capped, so storing them in the chat context is safe and cheap.
"""
from __future__ import annotations

import re
from typing import Iterable

from app.agent.guards import ToolRecord
from app.agent.preview import redact_preview_urls

MAX_ACTIONS = 5
MAX_LINE = 160

_URL = re.compile(r"https?://\S+", re.IGNORECASE)


def _line(text: str) -> str:
    first = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")
    first = _URL.sub("", redact_preview_urls(first)).strip()
    if len(first) > MAX_LINE:
        first = first[: MAX_LINE - 1].rstrip() + "\u2026"
    return first


def completed_actions(records: Iterable[ToolRecord]) -> tuple[str, ...]:
    """Result lines of successful write tools, in call order, deduplicated and capped."""
    out: list[str] = []
    for rec in records:
        if not rec.writes or rec.kind != "result":
            continue
        line = _line(rec.text)
        if line and line not in out:
            out.append(line)
    return tuple(out[-MAX_ACTIONS:])
