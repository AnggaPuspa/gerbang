"""Ask_Session buttons: answer keyboard (see ``app.ui.ask_ui``) and failure notice button.

Callback data (ASCII, well under 64 bytes):
  aq:e:<sid8>  end the session (only if <sid8> is the current session)
  aq:n:<sid8>  save the question that produced this answer as a note
  aq:c:<sid8>  continue: ask for the follow-up question (ForceReply prompt)
  aq:b:<sid8>  open the bank picker
  aq:s:<sid8>:<tok>  set the session bank (``tok`` = sha1(bank_id)[:8] or ``_`` for all)
  aq:r:<sid8>  back from the bank picker
  aq:f         save the message a failure notice replies to
A button of a session that is no longer the current one answers SESSION_BUTTON_STALE and
changes nothing.

Question and answer text are never logged (Requirement 30).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any

from app import texts
from app.routines.ui import session_save_row, to_inline_markup
from app.store import LOCAL_TZ
from app.ui import ask_ui

logger = logging.getLogger(__name__)

CB_FAIL = "aq:f"
AQ_PATTERN = r"^aq:"
SID_LEN = 8
_CB_RE = re.compile(r"aq:([enbcr]):([0-9a-f]{8})")
_CB_PICK_RE = re.compile(r"aq:s:([0-9a-f]{8}):([0-9a-f]{8}|_)")


def sid8(session_id: str) -> str:
    return session_id[:SID_LEN]


def cb_end(session_id: str) -> str:
    return f"aq:e:{sid8(session_id)}"


def cb_note(session_id: str) -> str:
    return f"aq:n:{sid8(session_id)}"


def answer_markup(session_id: str, answer_markdown: str = ""):
    """Keyboard for the last message of an answer (see ``ask_ui.answer_keyboard``).

    ``answer_markdown`` is the answer text; its first sentences feed the copy button.
    """
    return ask_ui.answer_keyboard(session_id, answer_markdown)


def failure_markup():
    """Single **Simpan sebagai Catatan** button for a failure notice."""
    return to_inline_markup([session_save_row(CB_FAIL)])


def get_bot(context: Any, message: Any = None) -> Any:
    bot = getattr(context, "bot", None)
    if bot is None:
        bot = getattr(getattr(context, "application", None), "bot", None)
    if bot is None and message is not None:
        getter = getattr(message, "get_bot", None)
        if callable(getter):
            try:
                bot = getter()
            except Exception:  # noqa: BLE001
                bot = None
    return bot


async def strip_buttons(bot: Any, chat_id: Any, message_id: Any) -> None:
    """Remove the inline keyboard of a message. Never raises."""
    if bot is None or chat_id is None or not isinstance(message_id, int):
        return
    try:
        await bot.edit_message_reply_markup(
            chat_id=chat_id, message_id=message_id, reply_markup=None
        )
    except Exception as exc:  # noqa: BLE001 - not modified / not found / old message
        logger.info("could not remove buttons (%s)", type(exc).__name__)


async def attach_buttons(bot: Any, chat_id: Any, message_id: Any, markup: Any) -> None:
    """Add a keyboard to an already sent message. Never raises."""
    if bot is None or chat_id is None or not isinstance(message_id, int):
        return
    try:
        await bot.edit_message_reply_markup(
            chat_id=chat_id, message_id=message_id, reply_markup=markup
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("could not attach buttons (%s)", type(exc).__name__)


def end_session(store: Any, now: datetime, idle_minutes: int | None) -> tuple[bool, int | None]:
    """End the session. Returns (a session existed, id of its last answer message)."""
    last_id: int | None = None
    if idle_minutes is not None:
        session = store.get_ask_session(now, idle_minutes)
        if session is not None:
            last_id = store.last_answer_message_id(session.session_id)
    return store.end_ask_session(), last_id


def _chat_id(update: Any, query: Any) -> Any:
    chat = getattr(update, "effective_chat", None)
    cid = getattr(chat, "id", None)
    if cid is None:
        cid = getattr(getattr(query, "message", None), "chat_id", None)
    return cid


async def session_callback(update: Any, context: Any) -> None:
    """Handle every ``aq:`` button. Answers the callback query exactly once."""
    query = update.callback_query
    if query is None:
        return
    data = query.data or ""
    bot_data = context.application.bot_data
    store = bot_data["store"]
    settings = bot_data["settings"]
    idle = settings.followup_idle_minutes
    now = datetime.now(LOCAL_TZ)
    message = getattr(query, "message", None)
    message_id = getattr(message, "message_id", None)
    chat_id = _chat_id(update, query)
    bot = get_bot(context, message)

    try:
        if data == CB_FAIL:
            await _save_from_failure(query, bot_data, bot, chat_id, message, now)
            return
        pick = _CB_PICK_RE.fullmatch(data)
        match = _CB_RE.fullmatch(data)
        if pick is None and match is None:
            await query.answer()
            return
        action, prefix = ("s", pick.group(1)) if pick else (match.group(1), match.group(2))
        session = store.get_ask_session(now, idle)
        if action in ("e", "c", "b", "r", "s") and (
            session is None or sid8(session.session_id) != prefix
        ):
            await query.answer(texts.SESSION_BUTTON_STALE)
            return
        if action == "c":
            await ask_ui.handle_continue(query, bot, chat_id, store, session)
            return
        if action == "b":
            await ask_ui.handle_bank_picker(query, bot, chat_id, message_id, bot_data, session)
            return
        if action == "r":
            await ask_ui.handle_restore(query, bot, chat_id, message_id, store, session)
            return
        if action == "s":
            await ask_ui.handle_pick(
                query, bot, chat_id, message_id, bot_data, session, pick.group(2)
            )
            return
        if action == "e":
            await query.answer()
            _existed, last_id = end_session(store, now, idle)
            await strip_buttons(bot, chat_id, last_id if last_id is not None else message_id)
            if bot is not None and chat_id is not None:
                await bot.send_message(
                    chat_id, texts.FOLLOWUP_CLOSED, disable_notification=True
                )
            return
        await _save_answer_question(
            query, bot_data, bot, chat_id, message_id, prefix, session, now
        )
    except Exception as exc:  # noqa: BLE001 - a button must never crash the bot
        logger.error("session button failed (%s)", type(exc).__name__)
        try:
            await query.answer(texts.INTERNAL_ERROR)
        except Exception:  # noqa: BLE001
            pass


async def _save_answer_question(
    query: Any,
    bot_data: dict,
    bot: Any,
    chat_id: Any,
    message_id: Any,
    prefix: str,
    session: Any,
    now: datetime,
) -> None:
    store = bot_data["store"]
    record = store.get_answer_record(message_id) if isinstance(message_id, int) else None
    if record is not None and sid8(record.session_id) != prefix:
        await query.answer(texts.SESSION_BUTTON_STALE)
        return
    if (
        record is None
        or session is None
        or record.session_id != session.session_id
        or record.question_message_id is None
        or record.turn_seq is None
    ):
        await query.answer(texts.SESSION_SAVE_UNAVAILABLE, show_alert=True)
        return
    turn = next(
        (t for t in store.get_turns(session.session_id) if t.seq == record.turn_seq), None
    )
    if turn is None or not turn.question.strip():
        await query.answer(texts.SESSION_SAVE_UNAVAILABLE, show_alert=True)
        return
    await _save_note(
        query, bot_data, bot, chat_id, record.question_message_id, turn.question, now
    )


async def _save_from_failure(
    query: Any, bot_data: dict, bot: Any, chat_id: Any, message: Any, now: datetime
) -> None:
    original = getattr(message, "reply_to_message", None)
    text = getattr(original, "text", None)
    original_id = getattr(original, "message_id", None)
    if not text or not isinstance(original_id, int):
        await query.answer(texts.SESSION_SAVE_UNAVAILABLE, show_alert=True)
        return
    await _save_note(query, bot_data, bot, chat_id, original_id, text, now)


async def _save_note(
    query: Any,
    bot_data: dict,
    bot: Any,
    chat_id: Any,
    question_message_id: int,
    text: str,
    now: datetime,
) -> None:
    """Save through the capture pipeline. Touches neither the session nor its clock."""
    from app.capture.handlers import deliver_outcome

    service = bot_data["capture_service"]
    if service.existing(question_message_id) is not None:
        await query.answer(texts.SESSION_SAVE_ALREADY)
        return
    await query.answer()
    outcome = await service.save_text(question_message_id, text, now)
    if bot is not None and chat_id is not None:
        await deliver_outcome(
            bot,
            chat_id,
            question_message_id,
            outcome,
            reply_to_message_id=question_message_id,
        )
