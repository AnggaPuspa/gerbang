"""Pending confirmations for risky agent tools (single use, short lived)."""
from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.store import Store

PENDING_TTL_SECONDS = 600
PURGE_SECONDS = 3600
MAX_PENDING = 5
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,32}$")


@dataclass(frozen=True)
class PendingAction:
    tool: str
    args: dict
    summary: str


def create(store: Store, tool: str, args: dict, summary: str, now: datetime) -> str:
    """Store a pending action and return its 16-character URL-safe token."""
    token = secrets.token_urlsafe(12)
    store.agent_pending_add(
        token, tool, json.dumps(args, ensure_ascii=False), summary,
        int(now.timestamp()), MAX_PENDING,
    )
    return token


def take(store: Store, token: str, now: datetime) -> PendingAction | None:
    """Return and delete the action if token is valid and at most 10 minutes old."""
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        return None
    row = store.agent_pending_take(token, int(now.timestamp()), PENDING_TTL_SECONDS)
    if row is None:
        return None
    tool, args_json, summary = row
    try:
        args = json.loads(args_json)
    except (ValueError, TypeError):
        return None
    if not isinstance(args, dict):
        return None
    return PendingAction(tool=tool, args=args, summary=summary)


def purge(store: Store, now: datetime) -> int:
    """Delete rows older than 1 hour."""
    return store.agent_pending_purge(int((now - timedelta(seconds=PURGE_SECONDS)).timestamp()))
