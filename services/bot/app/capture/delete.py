"""Safe capture deletion and the **Hapus** callback.

The path always comes from ``captured_messages``, never from callback text. The
bot only removes the local file; gerbang-drive propagates the removal to
Hindsight.
"""

from __future__ import annotations

import logging
import os
import stat
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from app import texts
from app.capture.handlers import DELETE_CALLBACK_PREFIX, NOTES_PREFIX, make_preview
from app.security import UnsafePathError, safe_path
from app.store import LOCAL_TZ, to_local_iso
from app.ui import capture_ui, copy

logger = logging.getLogger(__name__)

# Callback patterns for the capture confirmation. main.py registers these (task 11.1).
DELETE_CALLBACK_PATTERN = r"^del:\d+$"
DELETE_FLOW_PATTERN = r"^(dy|dn|un):\d+$"
LAST_PATTERN = r"^ls:$"


class DeleteStatus(Enum):
    DELETED = "deleted"  # file removed now (or missing) and row newly marked deleted
    ALREADY_GONE = "already_gone"  # row was already marked deleted
    NOT_FOUND = "not_found"  # no such capture
    FAILED = "failed"  # unsafe path, non-regular file or OS error


@dataclass(frozen=True, slots=True)
class DeleteResult:
    status: DeleteStatus
    rel_path: str | None = None
    file_existed: bool = False


def delete_capture(
    store: Any,
    notes_dir: str,
    tg_message_id: int,
    now: datetime | None = None,
) -> DeleteResult:
    """Delete a capture's file and mark it deleted. Reusable by /undo.

    A file that is already missing is treated as deleted (the row is still
    marked). Raises nothing; failures are reported as ``DeleteStatus.FAILED``.
    """
    capture = store.get_capture(tg_message_id)
    if capture is None:
        return DeleteResult(DeleteStatus.NOT_FOUND)
    rel_path = capture.rel_path
    if capture.deleted_at is not None:
        return DeleteResult(DeleteStatus.ALREADY_GONE, rel_path)

    prefix = NOTES_PREFIX + "/"
    if not rel_path.startswith(prefix):
        logger.warning("capture %s has unexpected rel_path", tg_message_id)
        return DeleteResult(DeleteStatus.FAILED, rel_path)
    rel_in_notes = rel_path[len(prefix):]

    existed = False
    try:
        target = safe_path(notes_dir, rel_in_notes)
        try:
            st = os.lstat(target)
        except FileNotFoundError:
            st = None
        if st is not None:
            if not stat.S_ISREG(st.st_mode):
                logger.warning("capture %s target is not a regular file", tg_message_id)
                return DeleteResult(DeleteStatus.FAILED, rel_path)
            os.unlink(target)
            existed = True
    except (UnsafePathError, OSError):
        logger.exception("delete failed for tg_message_id=%s", tg_message_id)
        return DeleteResult(DeleteStatus.FAILED, rel_path)

    moment = now or datetime.now(LOCAL_TZ)
    store.mark_deleted(tg_message_id, to_local_iso(moment))
    return DeleteResult(DeleteStatus.DELETED, rel_path, existed)


async def undo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """``/undo``: delete the most recent non-deleted capture."""
    message = update.effective_message
    if message is None:
        return
    settings = context.application.bot_data["settings"]
    store = context.application.bot_data["store"]
    latest = store.latest_capture()
    if latest is None:
        await message.reply_text(texts.UNDO_NOTHING)
        return
    result = delete_capture(store, settings.notes_dir, latest.tg_message_id)
    if result.status is DeleteStatus.DELETED:
        await message.reply_text(texts.UNDO_DONE.format(path=result.rel_path))
    elif result.status is DeleteStatus.FAILED:
        await message.reply_text(texts.DELETE_FAILED)
    else:
        await message.reply_text(texts.UNDO_NOTHING)


def _format_local(captured_at: str) -> str:
    try:
        moment = datetime.fromisoformat(captured_at).astimezone(LOCAL_TZ)
    except ValueError:
        return captured_at
    return moment.strftime("%Y-%m-%d %H:%M")


def format_last(captures: list[Any]) -> str:
    """Build the ``/last`` reply text."""
    if not captures:
        return texts.LAST_EMPTY
    items = [
        texts.LAST_ITEM.format(
            index=i,
            time=_format_local(c.captured_at),
            path=c.rel_path,
            preview=make_preview(c.preview),
        )
        for i, c in enumerate(captures, start=1)
    ]
    return texts.LAST_HEADER + "\n\n" + "\n\n".join(items)


async def last_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """``/last``: list up to 5 recent non-deleted captures."""
    message = update.effective_message
    if message is None:
        return
    store = context.application.bot_data["store"]
    await message.reply_text(format_last(store.last_captures(5)))


def _parse_id(data: str, prefix: str) -> int | None:
    """The message id of ``<prefix><digits>``, or None for anything else."""
    if not data.startswith(prefix):
        return None
    raw = data[len(prefix):]
    if not raw or not raw.isascii() or not raw.isdigit():
        return None
    return int(raw)


async def _edit(query: Any, text: str, **kwargs: Any) -> None:
    """Edit the tapped message. A failure is logged by type and never raised."""
    try:
        await query.edit_message_text(text, **kwargs)
    except Exception as exc:
        logger.info("capture edit failed: %s", type(exc).__name__)


async def _result_text(
    query: Any, result: DeleteResult, done_text: str
) -> str | None:
    """Result text for a delete, or None after answering a failure alert."""
    if result.status is DeleteStatus.DELETED:
        return done_text.format(path=result.rel_path)
    if result.status is DeleteStatus.ALREADY_GONE:
        return texts.DELETE_ALREADY_GONE.format(path=result.rel_path)
    if result.status is DeleteStatus.NOT_FOUND:
        return texts.DELETE_NOT_FOUND
    await query.answer(texts.DELETE_FAILED, show_alert=True)
    return None


async def delete_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle ``del:<tg_message_id>``: ask for confirmation, delete nothing yet."""
    query = update.callback_query
    if query is None:
        return
    mid = _parse_id(query.data or "", DELETE_CALLBACK_PREFIX)
    if mid is None:
        await query.answer()
        return
    store = context.application.bot_data["store"]
    capture = store.get_capture(mid)
    if capture is None:
        await query.answer()
        await _edit(query, texts.DELETE_NOT_FOUND)
        return
    if capture.deleted_at is not None:
        await query.answer()
        await _edit(query, texts.DELETE_ALREADY_GONE.format(path=capture.rel_path))
        return
    await query.answer()
    await _edit(
        query, copy.CAPTURE_DELETE_ASK, reply_markup=capture_ui.delete_confirm_markup(mid)
    )


async def _confirm_delete(query: Any, context: Any, mid: int) -> None:
    settings = context.application.bot_data["settings"]
    store = context.application.bot_data["store"]
    result = delete_capture(store, settings.notes_dir, mid)
    text = await _result_text(query, result, texts.DELETE_DONE)
    if text is None:
        return
    await query.answer()
    # Editing without reply_markup removes the keyboard.
    await _edit(query, text)


async def _cancel_delete(query: Any, context: Any, mid: int) -> None:
    store = context.application.bot_data["store"]
    capture = store.get_capture(mid)
    if capture is None or capture.deleted_at is not None:
        await query.answer(copy.CAPTURE_STALE)
        return
    await query.answer()
    await _edit(
        query,
        capture_ui.confirmation_text(capture.kind, capture.rel_path, capture.preview),
        parse_mode=ParseMode.HTML,
        reply_markup=capture_ui.confirmation_markup(mid, capture.rel_path),
    )


async def _undo(query: Any, context: Any, mid: int) -> None:
    settings = context.application.bot_data["settings"]
    store = context.application.bot_data["store"]
    latest = store.latest_capture()
    if latest is None or latest.tg_message_id != mid:
        await query.answer(copy.CAPTURE_UNDO_STALE)
        return
    result = delete_capture(store, settings.notes_dir, mid)
    text = await _result_text(query, result, copy.CAPTURE_UNDONE)
    if text is None:
        return
    await query.answer()
    await _edit(query, text)


async def delete_flow_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle ``dy:``, ``dn:`` and ``un:`` taps. Answers the query exactly once."""
    query = update.callback_query
    if query is None:
        return
    data = query.data or ""
    for prefix, action in (
        (capture_ui.DELETE_YES_PREFIX, _confirm_delete),
        (capture_ui.DELETE_NO_PREFIX, _cancel_delete),
        (capture_ui.UNDO_PREFIX, _undo),
    ):
        mid = _parse_id(data, prefix)
        if mid is not None:
            await action(query, context, mid)
            return
    await query.answer()


async def last_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle ``ls:``: send the 5 latest notes as a new reply, confirmation unchanged."""
    query = update.callback_query
    if query is None:
        return
    await query.answer()
    if (query.data or "") != capture_ui.LAST_DATA:
        return
    store = context.application.bot_data["store"]
    try:
        await query.message.reply_text(format_last(store.last_captures(5)))
    except Exception as exc:
        logger.info("last list reply failed: %s", type(exc).__name__)
