"""Capture, Hapus callback, /last and /undo handlers.

This module currently holds the Quick Capture handlers (task 5.3). It never
calls an LLM or a Hindsight write endpoint.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from telegram import (
    InlineKeyboardMarkup,
    ReplyParameters,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from app import texts
from app.capture.cleaning import extract_urls
from app.capture.notes import NoteBody, note_slug
from app.capture.service import (
    ALLOWED_IMAGE_MIMES,
    ST_ALREADY,
    ST_ERROR,
    ST_REJECTED,
    ST_SAVED,
    CaptureOutcome,
    MediaRef,
    check_image_document,
    pick_photo_size,
)
from app.capture.writer import (
    write_unique,
    build_content,
    note_slug_rel,
    classify_message,
    format_captured_at,
)

from app.ui import capture_ui, kit
from app.ui.prompts import is_quiet

logger = logging.getLogger(__name__)

NOTES_PREFIX = "notes"
PREVIEW_LEN = 60
DELETE_CALLBACK_PREFIX = "del:"


def make_preview(text: str, limit: int = PREVIEW_LEN) -> str:
    """Single-line preview of the first ``limit`` characters."""
    flat = " ".join(text.split())
    return flat[:limit]


def _is_quiz_answer(message: Any, store: Any) -> bool:
    """True if the message replies to the active, unanswered-or-answered quiz message."""
    reply = getattr(message, "reply_to_message", None)
    getter = getattr(store, "get_active_quiz", None)
    if reply is None or getter is None:
        return False
    try:
        quiz = getter()
    except Exception:  # pragma: no cover - defensive; never block capture on this
        logger.exception("active quiz lookup failed")
        return False
    return quiz is not None and getattr(quiz, "quiz_message_id", None) == reply.message_id


def _delete_markup(message_id: int, path: str | None = None) -> InlineKeyboardMarkup:
    """The capture confirmation keyboard (Undo, 5 Terakhir, Hapus, Salin Path)."""
    return capture_ui.confirmation_markup(message_id, path)


async def capture_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Save a text/caption message as a raw Markdown note (idempotent)."""
    message = update.effective_message
    if message is None:
        return
    text = message.text or message.caption
    if not text or text.startswith("/"):
        return

    settings = context.application.bot_data["settings"]
    store = context.application.bot_data["store"]
    if _is_quiz_answer(message, store):
        return

    mid = message.message_id
    existing = store.get_capture(mid)
    if existing is not None:
        await message.reply_text(
            texts.CAPTURE_ALREADY_SAVED.format(path=existing.rel_path),
            reply_markup=None
            if existing.deleted_at
            else _delete_markup(mid, existing.rel_path),
        )
        return

    kind = classify_message(message)
    try:
        rel_in_notes = write_unique(
            settings.notes_dir,
            note_slug_rel(message.date, note_slug(kind, NoteBody(text=text))),
            build_content(mid, message.date, kind, text),
        )
        rel_path = f"{NOTES_PREFIX}/{rel_in_notes}"
        store.insert_capture(
            mid, rel_path, kind, make_preview(text), format_captured_at(message.date)
        )
    except Exception:
        logger.exception("capture failed for tg_message_id=%s", mid)
        await message.reply_text(texts.CAPTURE_WRITE_FAILED)
        return

    await message.reply_text(
        texts.CAPTURE_SAVED.format(path=rel_path),
        reply_markup=_delete_markup(mid, rel_path),
    )


# ---------------------------------------------------------------------------
# CaptureService front end (task 8.4)
#
# bot_data keys used here, set by the wiring in task 16.1:
#   "capture_service": CaptureService, "capture_queue": CaptureQueue,
#   "routine_repo": RoutineRepo (capture_retry table).
# Nothing below logs message text, captions, file ids or Telegram file URLs.
# ---------------------------------------------------------------------------

RETRY_CALLBACK_PREFIX = "cr:"
CATAT_RE = re.compile(r"^/catat(@\w+)?[ \t\r\n]*(.*)$", re.DOTALL)
_BOT_URL_ENTITY = "text_link"


def retry_markup(message_id: int) -> InlineKeyboardMarkup:
    return kit.markup(
        [[kit.btn(texts.CAPTURE_RETRY_BUTTON, f"{RETRY_CALLBACK_PREFIX}{message_id}")]]
    )


def render_outcome(
    outcome: CaptureOutcome, message_id: int
) -> tuple[str, str | None, InlineKeyboardMarkup | None]:
    """(text, parse_mode, markup) for an outcome. A saved outcome is HTML."""
    if outcome.status == ST_SAVED:
        text = capture_ui.confirmation_text(
            outcome.kind, outcome.path, outcome.notice or outcome.preview
        )
        return text, ParseMode.HTML, _delete_markup(message_id, outcome.path)
    if outcome.status == ST_ALREADY:
        markup = None if outcome.deleted else _delete_markup(message_id, outcome.path)
        return outcome.message or texts.INTERNAL_ERROR, None, markup
    markup = retry_markup(message_id) if outcome.retryable else None
    return outcome.message or texts.INTERNAL_ERROR, None, markup


def quiet_enabled(application: Any) -> bool:
    """Quiet_Mode state from the store in ``bot_data``; off when unavailable."""
    try:
        store = application.bot_data.get("store")
        return store is not None and bool(is_quiet(store))
    except Exception as exc:
        logger.error("quiet mode lookup failed: %s", type(exc).__name__)
        return False
async def _clear_reaction(bot: Any, chat_id: int, message_id: int) -> None:
    try:
        await bot.set_message_reaction(chat_id, message_id, reaction=[])
    except Exception as exc:
        logger.info("reaction clear failed: %s", type(exc).__name__)
async def deliver_outcome(
    bot: Any,
    chat_id: int,
    message_id: int,
    outcome: CaptureOutcome,
    *,
    progress_message_id: int | None = None,
    reply_to_message_id: int | None = None,
    quiet: bool = False,
    working: bool = False,
) -> int | None:
    """Edit the progress message into the result; send a new message if that fails.

    A saved outcome also gets the saved reaction on the original user message. The
    reaction never changes the result.

    With ``quiet`` a saved or already-saved outcome sends nothing (no reply, no
    buttons) and only sets the saved reaction; a leftover progress message is
    deleted. Any other outcome replies as usual. ``working`` says the working
    reaction was set, so it is cleared when a failure reply is sent instead.
    """
    if quiet and outcome.status in (ST_SAVED, ST_ALREADY):
        if progress_message_id is not None:
            try:
                await bot.delete_message(chat_id, progress_message_id)
            except Exception as exc:
                logger.info("progress delete failed: %s", type(exc).__name__)
        await capture_ui.react(bot, chat_id, message_id, capture_ui.REACT_SAVED)
        return None
    if quiet and working:
        await _clear_reaction(bot, chat_id, message_id)
    sent_id = await _send_outcome(
        bot,
        chat_id,
        message_id,
        outcome,
        progress_message_id=progress_message_id,
        reply_to_message_id=reply_to_message_id,
    )
    if outcome.status == ST_SAVED:
        await capture_ui.react(bot, chat_id, message_id, capture_ui.REACT_SAVED)
    return sent_id


async def _send_outcome(
    bot: Any,
    chat_id: int,
    message_id: int,
    outcome: CaptureOutcome,
    *,
    progress_message_id: int | None = None,
    reply_to_message_id: int | None = None,
) -> int | None:
    text, parse_mode, markup = render_outcome(outcome, message_id)
    if progress_message_id is not None:
        try:
            await bot.edit_message_text(
                text,
                chat_id=chat_id,
                message_id=progress_message_id,
                parse_mode=parse_mode,
                reply_markup=markup,
            )
            return progress_message_id
        except Exception as exc:
            logger.info("progress edit failed: %s", type(exc).__name__)
    kwargs: dict[str, Any] = {}
    if reply_to_message_id is not None:
        kwargs["reply_parameters"] = ReplyParameters(
            message_id=reply_to_message_id, allow_sending_without_reply=True
        )
    try:
        sent = await bot.send_message(
            chat_id, text, parse_mode=parse_mode, reply_markup=markup, **kwargs
        )
    except Exception as exc:
        logger.error("capture reply failed: %s", type(exc).__name__)
        return None
    return sent.message_id


async def start_capture(
    application: Any,
    *,
    chat_id: int,
    message_id: int,
    when: datetime,
    progress_text: str,
    job: Callable[[], Awaitable[CaptureOutcome]],
    reply_to_message_id: int | None = None,
    progress_message_id: int | None = None,
    retry: tuple[str, str, str | None] | None = None,
) -> bool:
    """Send (or reuse) the progress message, then run ``job`` on the capture queue.

    ``retry`` is ``(media_kind, file_id, caption)`` for media; a retryable failure
    stores it for 24 hours and a saved capture removes it. Returns False when this
    message is already being processed.
    """
    queue = application.bot_data["capture_queue"]
    bot = application.bot
    if queue.in_flight(message_id):
        return False
    quiet = quiet_enabled(application)
    if quiet:  # no progress text: the working reaction on the original message
        await capture_ui.react(bot, chat_id, message_id, capture_ui.REACT_WORKING)
    elif progress_message_id is None:
        kwargs: dict[str, Any] = {}
        if reply_to_message_id is not None:
            kwargs["reply_parameters"] = ReplyParameters(
                message_id=reply_to_message_id, allow_sending_without_reply=True
            )
        sent = await bot.send_message(chat_id, progress_text, **kwargs)
        progress_message_id = sent.message_id
    progress_id = progress_message_id

    async def work() -> None:
        repo = application.bot_data.get("routine_repo")
        try:
            outcome = await job()
        except Exception as exc:
            logger.error("capture job failed: %s", type(exc).__name__)
            outcome = CaptureOutcome(ST_ERROR, message=texts.INTERNAL_ERROR)
        if retry is not None and repo is not None:
            try:
                if outcome.retryable:
                    repo.put_capture_retry(
                        message_id, retry[0], retry[1], retry[2], progress_id, when
                    )
                elif outcome.status in (ST_SAVED, ST_ALREADY):
                    repo.delete_capture_retry(message_id)
            except Exception as exc:
                logger.error("capture retry record failed: %s", type(exc).__name__)
        await deliver_outcome(
            bot,
            chat_id,
            message_id,
            outcome,
            progress_message_id=progress_id,
            reply_to_message_id=reply_to_message_id,
            quiet=quiet,
            working=quiet,
        )

    if not queue.submit(message_id, work):
        await deliver_outcome(
            bot,
            chat_id,
            message_id,
            CaptureOutcome(ST_REJECTED, message=texts.CAPTURE_IN_PROGRESS),
            progress_message_id=progress_id,
            reply_to_message_id=reply_to_message_id,
            quiet=quiet,
            working=quiet,
        )
        return False
    return True


def media_job(
    service: Any, message_id: int, ref: MediaRef, when: datetime
) -> Callable[[], Awaitable[CaptureOutcome]]:
    """The pipeline for a media reference; shared by the first try and **Coba lagi**."""
    if ref.kind == "photo":
        return lambda: service.capture_photo(message_id, ref, when)
    return lambda: service.capture_voice(message_id, ref, when)


def _url_entities(message: Any) -> list[str]:
    found: list[str] = []
    for entity in list(getattr(message, "entities", None) or []) + list(
        getattr(message, "caption_entities", None) or []
    ):
        url = getattr(entity, "url", None)
        if str(getattr(entity, "type", "")) == _BOT_URL_ENTITY and url:
            found.append(url)
    return found


async def capture_text(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    *,
    is_forward: bool = False,
) -> None:
    """Save ``text`` through the text pipeline (link extraction unless forwarded)."""
    message = update.effective_message
    if message is None:
        return
    service = context.application.bot_data["capture_service"]
    mid = message.message_id
    when = message.date
    extra = [] if is_forward else _url_entities(message)
    if not is_forward and (extract_urls(text) or extra):
        if (found := service.existing(mid)) is not None:
            await deliver_outcome(
                context.bot, message.chat_id, mid, found, reply_to_message_id=mid,
                quiet=quiet_enabled(context.application),
            )
            return
        started = await start_capture(
            context.application,
            chat_id=message.chat_id,
            message_id=mid,
            when=when,
            progress_text=texts.CAPTURE_PROGRESS_LINK,
            job=lambda: service.capture_link(mid, text, when, extra_urls=extra),
            reply_to_message_id=mid,
        )
        if not started:
            await message.reply_text(texts.CAPTURE_IN_PROGRESS)
        return
    outcome = await service.save_text(mid, text, when, is_forward=is_forward)
    await deliver_outcome(
        context.bot, message.chat_id, mid, outcome, reply_to_message_id=mid,
        quiet=quiet_enabled(context.application),
    )


async def capture_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Capture a voice, audio, photo or image-document message."""
    message = update.effective_message
    if message is None:
        return
    settings = context.application.bot_data["settings"]
    service = context.application.bot_data["capture_service"]
    mid = message.message_id
    caption = message.caption or None
    ref: MediaRef | None = None
    if message.voice is not None:
        v = message.voice
        ref = MediaRef("voice", v.file_id, caption, v.duration, v.file_size, v.mime_type)
    elif message.audio is not None:
        a = message.audio
        ref = MediaRef(
            "audio", a.file_id, caption, a.duration, a.file_size, a.mime_type, a.file_name
        )
    elif message.photo:
        size = pick_photo_size(message.photo, settings.capture_image_max_bytes)
        if size is None:
            await message.reply_text(
                texts.CAPTURE_IMAGE_TOO_BIG.format(
                    limit=f"{settings.capture_image_max_bytes / 1_048_576:g}"
                )
            )
            return
        ref = MediaRef("photo", size.file_id, caption, None, size.file_size, "image/jpeg")
    elif message.document is not None:
        d = message.document
        if (d.mime_type or "").lower() not in ALLOWED_IMAGE_MIMES:
            await message.reply_text(texts.CAPTURE_UNSUPPORTED)
            return
        if not check_image_document(
            d.mime_type, d.file_size, max_bytes=settings.capture_image_max_bytes
        ):
            await message.reply_text(
                texts.CAPTURE_IMAGE_TOO_BIG.format(
                    limit=f"{settings.capture_image_max_bytes / 1_048_576:g}"
                )
            )
            return
        ref = MediaRef("photo", d.file_id, caption, None, d.file_size, d.mime_type)
    if ref is None:
        await message.reply_text(texts.CAPTURE_UNSUPPORTED)
        return

    early = service.precheck_media(mid, ref)  # duplicate, limits, provider set up
    if early is not None:
        await deliver_outcome(
            context.bot, message.chat_id, mid, early, reply_to_message_id=mid,
            quiet=quiet_enabled(context.application),
        )
        return
    progress = (
        texts.CAPTURE_PROGRESS_PHOTO
        if ref.kind == "photo"
        else texts.CAPTURE_PROGRESS_VOICE
    )
    started = await start_capture(
        context.application,
        chat_id=message.chat_id,
        message_id=mid,
        when=message.date,
        progress_text=progress,
        job=media_job(service, mid, ref, message.date),
        reply_to_message_id=mid,
        retry=(ref.kind, ref.file_id, ref.caption),
    )
    if not started:
        await message.reply_text(texts.CAPTURE_IN_PROGRESS)


async def catat_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """``/catat <isi>``: always save ``<isi>``; never touches the Ask_Session."""
    message = update.effective_message
    if message is None or not message.text:
        return
    match = CATAT_RE.match(message.text)
    body = match.group(2).strip() if match else ""
    if not body:
        await message.reply_text(texts.CATAT_USAGE)
        return
    await capture_text(update, context, body)


async def unsupported_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Reply to non-text messages (no text and no caption)."""
    message = update.effective_message
    if message is None or message.text or message.caption:
        return
    await message.reply_text(texts.CAPTURE_UNSUPPORTED)
