"""``cr:<message_id>`` callback: the **Coba lagi** button of a failed media capture.

The ``capture_retry`` row (message id, media kind, file_id, caption, progress
message id, creation time) lives for 24 hours. A second tap while the capture
is queued or running is answered with "sedang diproses". Nothing here logs the
file id, the caption or any Telegram file URL.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from telegram import Update
from telegram.ext import ContextTypes

from app import texts
from app.capture.handlers import RETRY_CALLBACK_PREFIX, media_job, start_capture
from app.capture.service import MediaRef

logger = logging.getLogger(__name__)

RETRY_TTL_SECONDS = 24 * 3600
_MEDIA_KINDS = frozenset({"voice", "audio", "photo"})


def parse_retry_data(data: str) -> int | None:
    """Message id from ``cr:<id>``, or None for any other shape."""
    if not data.startswith(RETRY_CALLBACK_PREFIX):
        return None
    raw = data[len(RETRY_CALLBACK_PREFIX):]
    if not raw.isascii() or not raw.isdigit():
        return None
    return int(raw)


async def retry_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    message_id = parse_retry_data(query.data or "")
    if message_id is None:
        await query.answer()
        return

    bot_data = context.application.bot_data
    queue = bot_data["capture_queue"]
    repo = bot_data["routine_repo"]
    service = bot_data["capture_service"]

    if queue.in_flight(message_id):  # in-flight protection (Requirement 7.4)
        await query.answer(texts.CAPTURE_IN_PROGRESS)
        return

    record = repo.get_capture_retry(message_id)
    clock = bot_data.get("clock")
    now = clock.now() if clock is not None else datetime.now(timezone.utc)
    if (
        record is None
        or record.media_kind not in _MEDIA_KINDS
        or now.timestamp() - record.created_at > RETRY_TTL_SECONDS
        or query.message is None
    ):
        await query.answer(texts.CAPTURE_RETRY_EXPIRED, show_alert=True)
        if record is not None:
            repo.delete_capture_retry(message_id)
        return

    existing = service.existing(message_id)
    if existing is not None:  # saved meanwhile: nothing to retry
        repo.delete_capture_retry(message_id)
        await query.answer(existing.message or texts.SESSION_SAVE_ALREADY)
        return

    ref = MediaRef(record.media_kind, record.file_id, record.caption)
    when = datetime.fromtimestamp(record.created_at, tz=timezone.utc)
    progress_text = (
        texts.CAPTURE_PROGRESS_PHOTO
        if ref.kind == "photo"
        else texts.CAPTURE_PROGRESS_VOICE
    )
    progress_id = query.message.message_id
    chat_id = query.message.chat_id
    try:
        # Replace the failure notice (and its button) with the progress text.
        await query.edit_message_text(progress_text)
    except Exception as exc:
        logger.info("retry progress edit failed: %s", type(exc).__name__)
    started = await start_capture(
        context.application,
        chat_id=chat_id,
        message_id=message_id,
        when=when,
        progress_text=progress_text,
        job=media_job(service, message_id, ref, when),
        progress_message_id=progress_id,
        retry=(ref.kind, ref.file_id, ref.caption),
    )
    await query.answer(None if started else texts.CAPTURE_IN_PROGRESS)
