"""Capture confirmation text and keyboards, delete confirmation and reactions.

Pure builders: they need no Telegram connection. Nothing here logs message text.
"""
from __future__ import annotations

import html
import logging
from typing import Any

from telegram import InlineKeyboardMarkup, ReactionTypeEmoji

from app.capture.cleaning import one_line
from app.i18n import t
from app.ui import copy, kit

logger = logging.getLogger(__name__)

# 📝 is not an allowed bot reaction, so a saved note gets the writing hand.
REACT_SAVED = "\u270d"
REACT_WORKING = "\U0001f440"

PREVIEW_MAX = 300

# Callback data prefixes (all ASCII, short).
UNDO_PREFIX = "un:"
DELETE_ASK_PREFIX = "del:"
DELETE_YES_PREFIX = "dy:"
DELETE_NO_PREFIX = "dn:"
LAST_DATA = "ls:"

_HEADLINE_KEYS = {
    "voice": "uploads.HEADLINE_VOICE",
    "audio": "uploads.HEADLINE_VOICE",
    "link": "uploads.HEADLINE_LINK",
    "photo": "uploads.HEADLINE_PHOTO",
}
_PREVIEW_KINDS = frozenset({"voice", "audio", "link", "photo"})


def _esc(value: str) -> str:
    return html.escape(value, quote=False)


def file_name(path: str | None) -> str:
    """The last path segment, without directories."""
    if not path:
        return ""
    return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _preview_fragment(preview: str | None) -> str:
    """Escaped one-line preview whose escaped length is at most PREVIEW_MAX."""
    if not preview:
        return ""
    lo, hi = 0, PREVIEW_MAX
    best = ""
    while lo < hi:  # largest cut whose escaped form still fits
        mid = (lo + hi + 1) // 2
        escaped = _esc(one_line(preview, mid))
        if len(escaped) <= PREVIEW_MAX:
            best, lo = escaped, mid
        else:
            hi = mid - 1
    return best


def confirmation_text(kind: str | None, path: str | None, preview: str | None = None) -> str:
    """HTML confirmation. First line: icon, "saved" and the file name in <code>.

    Voice, link and photo add one collapsed expandable quote with a short preview
    when there is one. Text and forward never do.
    """
    head = t(_HEADLINE_KEYS.get(kind or "", "uploads.HEADLINE_DEFAULT"))
    name = file_name(path)
    first = f"{head} · <code>{_esc(name)}</code>" if name else head
    if kind in _PREVIEW_KINDS:
        fragment = _preview_fragment(preview)
        if fragment:
            return f"{first}\n<blockquote expandable>{fragment}</blockquote>"
    return first


def confirmation_markup(message_id: int, path: str | None = None) -> InlineKeyboardMarkup:
    """Row 1: Undo, 5 Terakhir, Hapus (danger). Row 2: copy button with the path."""
    keyboard = [
        [
            kit.btn(copy.UNDO, f"{UNDO_PREFIX}{message_id}"),
            kit.btn(copy.LAST_FIVE, LAST_DATA),
            kit.btn(copy.DELETE, f"{DELETE_ASK_PREFIX}{message_id}", style=kit.DANGER),
        ]
    ]
    if path:
        keyboard.append([kit.copy_btn(copy.CAPTURE_COPY_PATH, path)])
    return kit.markup(keyboard)


def delete_confirm_markup(message_id: int) -> InlineKeyboardMarkup:
    """Safe option on the left, destructive option on the right."""
    return kit.markup(
        [
            [
                kit.btn(copy.CANCEL, f"{DELETE_NO_PREFIX}{message_id}"),
                kit.btn(copy.YES_DELETE, f"{DELETE_YES_PREFIX}{message_id}", style=kit.DANGER),
            ]
        ]
    )


async def react(bot: Any, chat_id: int, message_id: int, emoji: str) -> bool:
    """Set one reaction on a message. Never raises; logs the exception type only."""
    try:
        await bot.set_message_reaction(
            chat_id, message_id, reaction=[ReactionTypeEmoji(emoji)]
        )
    except Exception as exc:
        logger.info("reaction failed: %s", type(exc).__name__)
        return False
    return True
