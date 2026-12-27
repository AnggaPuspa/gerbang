"""Write the session trace into the chat context for the turns that do not end in a plain answer.

Every function is best effort: lost context must never hide the reply the user is waiting for.
Nothing is logged except exception type names.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from app.agent import context as chat_context, copy, trace
from app.agent.preview import redact_preview_urls

log = logging.getLogger(__name__)


def _safe(fn, *args) -> None:
    try:
        fn(*args)
    except Exception as exc:  # noqa: BLE001
        log.warning("context append failed: %s", type(exc).__name__)


def remember_failed(store: Any, exc: BaseException, user_text: str | None, now: datetime) -> None:
    """A turn ended by an error after tools ran: keep the request and what already happened."""
    lines = tuple(getattr(exc, "trace_lines", ()) or ())
    if lines and user_text is not None:
        _safe(chat_context.append_user, store, user_text, now, lines)


def remember_pending(store: Any, user_text: str, result: Any, now: datetime) -> None:
    """A confirmation card was shown: keep the request, the earlier tools and the waiting status."""
    info = result.pending
    lines = tuple(result.actions) or trace.build_lines([], (info.tool, info.args))
    _safe(chat_context.append, store, user_text, copy.CONFIRM_WAITING_CONTEXT, now, lines)


def remember_cancelled(store: Any, tool: str, args: dict, now: datetime) -> None:
    lines = trace.action_line(tool, trace.CANCELLED, args)
    _safe(chat_context.append, store, copy.CONFIRM_CANCEL_CONTEXT_USER, copy.CONFIRM_CANCEL_CONTEXT, now, lines)


def remember_confirmed(store: Any, tool: str, args: dict, shown: Any, now: datetime) -> None:
    """The user tapped Setuju: keep the outcome so follow-ups ("hapus sekalian foldernya") have the path."""
    body = shown.plain.strip()
    if shown.ok:
        line = f"Aksi terkonfirmasi berhasil: {body.removeprefix('Selesai, ')}"
    else:
        line = f"Aksi terkonfirmasi gagal. {body}"
    status = trace.OK if shown.ok else trace.FAILED
    lines = trace.action_line(tool, status, args, shown.path or "")
    _safe(
        chat_context.append, store, copy.CONFIRM_CONTEXT_USER, redact_preview_urls(line), now, lines
    )
