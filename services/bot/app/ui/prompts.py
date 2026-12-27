"""UI prompts (ForceReply messages the bot sent) and Quiet_Mode helpers.

A prompt is remembered in ``bot_setting`` under ``uip:<prompt_message_id>`` with the JSON
value ``{"k": kind, "r": ref, "t": created_epoch_seconds}``. It is valid for 15 minutes
and kept for 24 hours, so a late reply gets the expired notice instead of being captured
as a note. Housekeeping calls ``purge_prompts``.

Never log message text, only exception type names.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from telegram import ForceReply

from app.store import Store
from app.ui.copy import PROMPT_EXPIRED

log = logging.getLogger(__name__)

PROMPT_PREFIX = "uip:"
QUIET_KEY = "ui_quiet_mode"
VALID_SECONDS = 15 * 60
KEEP_SECONDS = 24 * 60 * 60

# Handler contract: ``async fn(update, context, ref)``; the prompt key is already deleted.
PromptHandler = Callable[[Any, Any, str], Awaitable[None]]
_HANDLERS: dict[str, PromptHandler] = {}
_BOUND_STORE: Store | None = None


def bind_store(store: Store | None) -> None:
    """Set the Store ask_for_input uses when no ``store=`` is passed (wiring calls this)."""
    global _BOUND_STORE
    _BOUND_STORE = store


@dataclass(frozen=True)
class Prompt:
    kind: str
    ref: str
    created_ts: int


def _key(message_id: int) -> str:
    return f"{PROMPT_PREFIX}{message_id}"


def _ts(now: datetime) -> int:
    return int(now.timestamp())


def put_prompt(store: Store, message_id: int, kind: str, ref: str, now: datetime) -> None:
    value = json.dumps({"k": kind, "r": ref, "t": _ts(now)}, separators=(",", ":"))
    store.set_setting(_key(message_id), value)


def _parse(value: str) -> Prompt | None:
    try:
        data = json.loads(value)
        return Prompt(kind=str(data["k"]), ref=str(data["r"]), created_ts=int(data["t"]))
    except (ValueError, KeyError, TypeError):
        return None


def get_prompt(store: Store, message_id: int, now: datetime) -> tuple[Prompt, bool] | None:
    """Return ``(prompt, expired)`` or None when missing or unreadable.

    ``expired`` is True once the prompt is older than 15 minutes.
    """
    raw = store.get_setting(_key(message_id))
    if raw is None:
        return None
    prompt = _parse(raw)
    if prompt is None:
        return None
    return prompt, (_ts(now) - prompt.created_ts) > VALID_SECONDS


def delete_prompt(store: Store, message_id: int) -> None:
    store.delete_setting(_key(message_id))


def purge_prompts(store: Store, now: datetime) -> int:
    """Delete prompts older than 24 hours (and unreadable ones). Returns the count."""
    removed = 0
    cutoff = _ts(now) - KEEP_SECONDS
    for key, value in store.settings_with_prefix(PROMPT_PREFIX):
        prompt = _parse(value)
        if prompt is None or prompt.created_ts < cutoff:
            store.delete_setting(key)
            removed += 1
    return removed


async def ask_for_input(
    bot: Any,
    chat_id: int,
    text: str,
    kind: str,
    ref: str,
    placeholder: str,
    *,
    store: Store | None = None,
    now: datetime | None = None,
) -> Any:
    """Send a ForceReply message and remember it as a prompt keyed by its message id.

    The prompt is stored in ``store`` or, when omitted, in the Store given to ``bind_store``.
    """
    store = store or _BOUND_STORE
    if store is None:
        raise ValueError("no store: pass store= or call bind_store first")
    sent = await bot.send_message(
        chat_id=chat_id,
        text=text,
        reply_markup=ForceReply(input_field_placeholder=placeholder),
    )
    put_prompt(store, sent.message_id, kind, ref, now or datetime.now(timezone.utc))
    return sent


def register_prompt_handler(kind: str, fn: PromptHandler) -> None:
    _HANDLERS[kind] = fn


def _clock_now(bot_data: Any) -> datetime:
    clock = bot_data.get("clock") if hasattr(bot_data, "get") else None
    return clock.now() if clock is not None else datetime.now(timezone.utc)


async def ui_input_handler(update: Any, context: Any) -> None:
    """Handle a reply to a UI prompt: reject an expired one, else call its handler."""
    message = getattr(update, "effective_message", None)
    replied = getattr(message, "reply_to_message", None)
    if message is None or replied is None:
        return
    bot_data = context.application.bot_data
    store: Store = bot_data["store"]
    found = get_prompt(store, replied.message_id, _clock_now(bot_data))
    if found is None:
        return
    prompt, expired = found
    delete_prompt(store, replied.message_id)
    handler = None if expired else _HANDLERS.get(prompt.kind)
    if handler is None:
        if not expired:
            log.warning("ui prompt without handler kind=%s", prompt.kind)
        await message.reply_text(PROMPT_EXPIRED)
        return
    await handler(update, context, prompt.ref)


def is_quiet(store: Store) -> bool:
    return store.get_setting(QUIET_KEY) == "1"


def set_quiet(store: Store, on: bool) -> None:
    store.set_setting(QUIET_KEY, "1" if on else "0")
