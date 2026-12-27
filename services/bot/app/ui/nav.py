"""Screens and in-place navigation.

A ``Screen`` is data (text plus keyboard rows). Builders registered with
``@screen(key)`` turn a tap on ``nv:<key>[:arg...]`` into a Screen, and
``nv_callback`` edits the tapped message in place. Nothing here raises to the
caller on a Telegram failure, and logs hold exception type names only.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from telegram import InlineKeyboardButton, LinkPreviewOptions
from telegram.error import BadRequest, TelegramError

from app.telegram_format import telegram_html_to_plain
from app.ui import kit
from app.ui.copy import BUTTON_ERROR, UNKNOWN_BUTTON

log = logging.getLogger(__name__)

_NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


@dataclass(frozen=True)
class Screen:
    text: str
    rows: list[list[InlineKeyboardButton]] = field(default_factory=list)
    parse_mode: str | None = "HTML"


@dataclass(frozen=True)
class UiContext:
    bot_data: Any
    bot: Any
    now: datetime
    chat_id: int | None = None
    message: Any = None


ScreenBuilder = Callable[[UiContext, tuple[str, ...]], Awaitable[Screen]]

SCREENS: dict[str, ScreenBuilder] = {}


def screen(key: str) -> Callable[[ScreenBuilder], ScreenBuilder]:
    """Register a builder for ``nv:<key>``. The builder gets the segments after the key."""

    def register(builder: ScreenBuilder) -> ScreenBuilder:
        SCREENS[key] = builder
        return builder

    return register


# --- helpers ----------------------------------------------------------------


def _err(exc: BaseException) -> str:
    return type(exc).__name__


def _is_not_modified(exc: BadRequest) -> bool:
    return "not modified" in str(exc).lower()


def _is_message_gone(exc: BadRequest) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "message to edit not found",
            "message can't be edited",
            "message is too old",
            "message_id_invalid",
            "message identifier is not specified",
            "message to be edited",
        )
    )


def _is_parse_error(exc: BadRequest) -> bool:
    text = str(exc).lower()
    return "parse entities" in text or "can't parse" in text or "unsupported start tag" in text


def _chat_id_of(message: Any) -> int | None:
    chat_id = getattr(message, "chat_id", None)
    if chat_id is None:
        chat_id = getattr(getattr(message, "chat", None), "id", None)
    return chat_id


def _now(bot_data: Any) -> datetime:
    try:
        clock = bot_data.get("clock") if bot_data is not None else None
        if clock is not None:
            return clock.now()
    except Exception as exc:  # noqa: BLE001 - a broken clock must not block navigation
        log.warning("clock failed: %s", _err(exc))
    return datetime.now(timezone.utc)


# --- sending and editing ----------------------------------------------------


async def send_screen(message_or_bot: Any, screen: Screen, **kw: Any) -> Any:
    """Send a Screen as a new message and return it.

    ``message_or_bot`` is a Message (uses ``reply_text``) or a Bot (uses
    ``send_message``; pass ``chat_id=`` in ``kw``). Rejected HTML falls back to
    plain text. Other Telegram errors propagate to the caller.
    """
    target = (
        message_or_bot.reply_text
        if hasattr(message_or_bot, "reply_text")
        else message_or_bot.send_message
    )
    markup = kit.markup(screen.rows) if screen.rows else None
    kw.setdefault("link_preview_options", _NO_PREVIEW)
    if markup is not None:
        kw["reply_markup"] = markup
    try:
        return await target(text=screen.text, parse_mode=screen.parse_mode, **kw)
    except BadRequest as exc:
        if screen.parse_mode is None or not _is_parse_error(exc):
            raise
        log.warning("HTML rejected, sending plain text: %s", _err(exc))
    return await target(text=telegram_html_to_plain(screen.text), parse_mode=None, **kw)


async def _send_replacement(query: Any, screen: Screen) -> None:
    message = getattr(query, "message", None)
    if message is not None and hasattr(message, "reply_text"):
        await send_screen(message, screen)
        return
    chat_id = _chat_id_of(message)
    bot = query.get_bot() if hasattr(query, "get_bot") else None
    if chat_id is None or bot is None:
        log.warning("no target for replacement message")
        return
    await send_screen(bot, screen, chat_id=chat_id)


async def edit_screen(query: Any, screen: Screen) -> None:
    """Edit the tapped message in place. Never raises."""
    try:
        markup = kit.markup(screen.rows) if screen.rows else None
        kw: dict[str, Any] = {"link_preview_options": _NO_PREVIEW}
        if markup is not None:
            kw["reply_markup"] = markup
        try:
            await query.edit_message_text(screen.text, parse_mode=screen.parse_mode, **kw)
            return
        except BadRequest as exc:
            if _is_not_modified(exc):
                return
            if _is_message_gone(exc):
                log.info("message gone, sending a new one: %s", _err(exc))
                await _send_replacement(query, screen)
                return
            if screen.parse_mode is None or not _is_parse_error(exc):
                raise
            log.warning("HTML rejected, editing as plain text: %s", _err(exc))
        try:
            await query.edit_message_text(
                telegram_html_to_plain(screen.text), parse_mode=None, **kw
            )
        except BadRequest as exc:
            if _is_not_modified(exc):
                return
            raise
    except Exception as exc:  # noqa: BLE001 - UI edits must never break a handler
        log.warning("edit_screen failed: %s", _err(exc))


# --- callback ---------------------------------------------------------------


async def _answer(query: Any, text: str | None = None) -> None:
    try:
        await query.answer(text) if text else await query.answer()
    except Exception as exc:  # noqa: BLE001 - e.g. query too old
        log.warning("answer failed: %s", _err(exc))


async def nv_callback(update: Any, context: Any) -> None:
    """Handle ``nv:`` taps. Answers the query exactly once and never raises."""
    query = getattr(update, "callback_query", None)
    if query is None:
        return
    try:
        parts = kit.parse_nv(query.data or "")
        builder = SCREENS.get(parts[0]) if parts else None
        if builder is None:
            await _answer(query, UNKNOWN_BUTTON)
            return
        bot_data = getattr(context, "bot_data", None)
        message = getattr(query, "message", None)
        ctx = UiContext(
            bot_data=bot_data,
            bot=getattr(context, "bot", None),
            now=_now(bot_data),
            chat_id=_chat_id_of(message),
            message=message,
        )
        try:
            built = await builder(ctx, parts[1:])
            if not isinstance(built, Screen):
                raise TypeError("builder did not return a Screen")
        except Exception as exc:  # noqa: BLE001 - builder errors become a toast
            log.warning("screen builder failed: %s", _err(exc))
            await _answer(query, BUTTON_ERROR)
            return
        await _answer(query)
        await edit_screen(query, built)
    except Exception as exc:  # noqa: BLE001 - last resort, handlers must not raise
        log.warning("nv_callback failed: %s", _err(exc))
