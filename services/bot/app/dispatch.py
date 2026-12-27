"""The single non-command message handler. Routing rules live in `app.routing`.

`build_facts` reads stored state; `decide_route` (pure) picks the route once;
`dispatch` hands the message to the matching handler. Message text is never logged.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import re
from datetime import datetime
from typing import Any

from telegram import Update
from telegram.ext import ContextTypes

from app import texts
from app.capture import handlers as capture_handlers
from app.capture.cleaning import is_url_only
from app.memory import followup
from app.memory.history import AnswerState
from app.routing import MessageFacts, MessageKind, ReplyTarget, Route, decide_route
from app.store import LOCAL_TZ
from app.study import refresher
from app.ui import prompts

logger = logging.getLogger(__name__)

ROUTINE_INPUT_HOOK = "routine_input_handler"  # bot_data hook, set by wiring (task 16.1)
FOLLOWUP_LOCKS = "followup_locks"
_IMAGE_MIME_PREFIX = "image/"
_SUBMIT_CAPTION_RE = re.compile(
    r"\b(kumpul\w*|ngumpul\w*|submit\w*|upload\w*|unggah\w*|setor\w*)\b", re.IGNORECASE
)
_DRIVE_CAPTION_RE = re.compile(
    r"\b(?:(?:up|simpan\w*|taruh\w*|masukin|masukkan)\s+(?:ke\s+|di\s+)?(?:drive|folder)"
    r"|ke\s+drive"
    r"|(?:baca\w*|rangkum\w*|ringkas\w*|jelas\w*|isi(?:nya)?|apa)\s+(?:dulu\s+)?"
    r"(?:file|dokumen|pdf|ini|isi)\b)",
    re.IGNORECASE,
)


def _kind(message: Any) -> MessageKind:
    if getattr(message, "text", None):
        return MessageKind.TEXT
    if getattr(message, "voice", None) is not None:
        return MessageKind.VOICE
    if getattr(message, "audio", None) is not None:
        return MessageKind.AUDIO
    if getattr(message, "photo", None):
        return MessageKind.PHOTO
    doc = getattr(message, "document", None)
    caption = (getattr(message, "caption", None) or "").strip()
    mime = (getattr(doc, "mime_type", None) or "").lower()
    is_image = mime.startswith(_IMAGE_MIME_PREFIX)
    if doc is not None and caption and (not is_image or _SUBMIT_CAPTION_RE.search(caption)):
        return MessageKind.DOCUMENT_SUBMIT  # non-image + any caption: the agent gets file and caption
    if doc is not None and is_image:
        return MessageKind.IMAGE_DOCUMENT
    if doc is not None and not caption:
        return MessageKind.DOCUMENT_FILE  # remembered for a later "simpan ke Drive"
    if getattr(message, "caption", None):
        return MessageKind.CAPTION_ONLY
    return MessageKind.OTHER


def _is_free_caption_document(message: Any, kind: MessageKind) -> bool:
    """A non-image document with a free caption (no submit/Drive phrase) that did not reach
    the agent (agent off, reply or forward): the caption is saved as a note, as before."""
    if kind is not MessageKind.DOCUMENT_SUBMIT:
        return False
    mime = (getattr(getattr(message, "document", None), "mime_type", None) or "").lower()
    caption = getattr(message, "caption", None) or ""
    return not mime.startswith(_IMAGE_MIME_PREFIX) and not (
        _SUBMIT_CAPTION_RE.search(caption) or _DRIVE_CAPTION_RE.search(caption)
    )


def _is_forward(message: Any) -> bool:
    return (
        getattr(message, "forward_origin", None) is not None
        or getattr(message, "forward_date", None) is not None
    )


def _reply_target(message: Any, bot_data: Any, now: datetime, idle: int) -> ReplyTarget:
    reply = getattr(message, "reply_to_message", None)
    if reply is None:
        return ReplyTarget.NONE
    rid = getattr(reply, "message_id", None)
    if not isinstance(rid, int):
        return ReplyTarget.OTHER
    store = bot_data["store"]
    try:
        if refresher.is_quiz_reply(message, store):
            return ReplyTarget.QUIZ
        repo = bot_data.get("routine_repo")
        if repo is not None and repo.get_prompt(rid) is not None:
            return ReplyTarget.EDIT_PROMPT
        if prompts.get_prompt(store, rid, now) is not None:  # expired still routes
            return ReplyTarget.UI_PROMPT
        state = store.answer_message_state(rid, now, idle)
    except Exception as exc:  # noqa: BLE001 - a lookup failure falls through to capture
        logger.error("reply target lookup failed (%s)", type(exc).__name__)
        return ReplyTarget.OTHER
    if state is AnswerState.ACTIVE:
        return ReplyTarget.ANSWER_ACTIVE
    if state is AnswerState.ENDED:
        return ReplyTarget.ANSWER_ENDED
    return ReplyTarget.OTHER


def _agent_enabled(bot_data: Any) -> bool:
    try:
        return bot_data.get("agent") is not None
    except Exception:  # noqa: BLE001 - not mapping-like
        return False


def _voice_to_agent(bot_data: Any, settings: Any) -> bool:
    media = getattr(settings, "media", None)
    if not getattr(media, "voice_to_agent", False):
        return False
    try:
        return bot_data.get("media") is not None
    except Exception:  # noqa: BLE001 - not mapping-like
        return False


def build_facts(message: Any, bot_data: Any, now: datetime) -> MessageFacts:
    """Collect the inputs of `decide_route` for ``message``."""
    kind = _kind(message)
    text = getattr(message, "text", None) or ""
    settings = bot_data["settings"]
    idle = settings.followup_idle_minutes
    try:
        session_active = bot_data["store"].get_ask_session(now, idle) is not None
    except Exception as exc:  # noqa: BLE001
        logger.error("session lookup failed (%s)", type(exc).__name__)
        session_active = False
    is_text = kind is MessageKind.TEXT
    return MessageFacts(
        kind=kind,
        starts_with_slash=is_text and text.startswith("/"),
        is_forward=_is_forward(message),
        url_only=is_text and is_url_only(text),
        reply_target=_reply_target(message, bot_data, now, idle),
        session_active=session_active,
        agent_enabled=_agent_enabled(bot_data),
        voice_to_agent=_voice_to_agent(bot_data, settings),
    )


def _chat_lock(bot_data: Any, chat_id: Any) -> asyncio.Lock:
    locks = bot_data.setdefault(FOLLOWUP_LOCKS, {})
    lock = locks.get(chat_id)
    if lock is None:
        lock = locks[chat_id] = asyncio.Lock()
    return lock


async def _routine_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Hand off to the routine handler: bot_data hook first, then a lazy import
    of `app.routines.handlers.routine_input_handler` (created in task 14.6)."""
    handler = context.application.bot_data.get(ROUTINE_INPUT_HOOK)
    if handler is None:
        try:
            module = importlib.import_module("app.routines.handlers")
            handler = getattr(module, "routine_input_handler", None)
        except ImportError:
            handler = None
    if handler is None:
        logger.warning("routine input received but no handler is installed")
        return
    await handler(update, context)


async def _capture(update: Update, context: ContextTypes.DEFAULT_TYPE, facts: MessageFacts) -> None:
    message = update.effective_message
    if facts.kind is MessageKind.TEXT:
        await capture_handlers.capture_text(update, context, message.text, is_forward=facts.is_forward)
    elif facts.kind is MessageKind.CAPTION_ONLY or _is_free_caption_document(message, facts.kind):
        await capture_handlers.capture_text(update, context, message.caption, is_forward=facts.is_forward)
    else:
        await capture_handlers.capture_media(update, context)


async def dispatch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route one non-command message. Register with ``block=False``."""
    message = update.effective_message
    if message is None:
        return
    bot_data = context.application.bot_data
    facts = build_facts(message, bot_data, datetime.now(LOCAL_TZ))
    route = decide_route(facts)

    if route is Route.COMMAND:
        return  # command handlers own these
    if route is Route.QUIZ_ANSWER:
        await refresher.quiz_reply_handler(update, context)
    elif route is Route.ROUTINE_INPUT:
        await _routine_input(update, context)
    elif route is Route.UI_INPUT:
        await prompts.ui_input_handler(update, context)
    elif route in (Route.FOLLOWUP, Route.REOPEN):
        handler = followup.followup_handler if route is Route.FOLLOWUP else followup.reopen_handler
        async with _chat_lock(bot_data, getattr(message, "chat_id", None)):
            await handler(update, context)
    elif route is Route.AGENT:
        if facts.kind is MessageKind.TEXT:
            name = "agent_message"
        elif facts.kind in (MessageKind.DOCUMENT_SUBMIT, MessageKind.DOCUMENT_FILE):
            name = "agent_document"
        elif facts.kind in (MessageKind.VOICE, MessageKind.AUDIO):
            name = "agent_voice"
        else:
            name = "agent_photo"
        try:
            handler = getattr(importlib.import_module("app.agent.handlers"), name)
        except Exception as exc:  # noqa: BLE001 - never lose the message
            logger.warning("agent handler unavailable (%s)", type(exc).__name__)
            await _capture(update, context, facts)
            return
        async with _chat_lock(bot_data, getattr(message, "chat_id", None)):
            await handler(update, context)
    elif route is Route.CAPTURE:
        await _capture(update, context, facts)
    else:
        await message.reply_text(texts.CAPTURE_UNSUPPORTED)
