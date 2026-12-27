"""Follow-up chat: reply to an /ask answer to continue the conversation.

Question and answer text are never logged. Nothing here writes to notes/ or
``captured_messages``.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Sequence

from app import texts
from app.ai.openrouter import AIUnavailable
from app.memory import session_ui
from app.memory.ask import (
    _source_banks,
    generate_answer,
    retrieval_notice,
    lms_context_provider,
    retrieve,
    send_answer,
    split_telegram_text,
)
from app.memory.history import (
    AnswerState,
    Turn,
    budget_turns,
    clean_rewrite,
    window_turns,
)
from app.store import LOCAL_TZ, to_local_iso
from app.telegram_format import render_ask_html
from app.ui import copy
from app.ui.streaming import make_streamer

logger = logging.getLogger(__name__)

def _lms_extra(bot_data, question: str) -> str:
    provider = lms_context_provider(bot_data)
    return provider(question) if provider is not None else ""


REWRITE_TEMPERATURE = 0
REWRITE_MAX_TOKENS = 120
def _reply_target_id(message) -> int | None:
    target = getattr(message, "reply_to_message", None)
    mid = getattr(target, "message_id", None)
    return mid if isinstance(mid, int) else None


async def rewrite_query(router, turns: Sequence[Turn], message: str) -> str:
    """Rewrite ``message`` into a standalone query. Never raises."""
    if not turns:
        return message
    try:
        payload = json.dumps(
            {
                "riwayat": [{"q": t.question, "a": t.answer} for t in turns],
                "pesan": message,
            },
            ensure_ascii=False,
        )
        result = await router.chat(
            [
                {"role": "system", "content": texts.REWRITE_SYSTEM_PROMPT},
                {"role": "user", "content": payload},
            ],
            temperature=REWRITE_TEMPERATURE,
            max_tokens=REWRITE_MAX_TOKENS,
        )
        return clean_rewrite(getattr(result, "text", None), message)
    except Exception as exc:  # noqa: BLE001 - fall back to the raw message
        logger.warning("rewrite failed (%s)", type(exc).__name__)
        return clean_rewrite(None, message)


REOPEN_CONTEXT_CHARS = 1500


async def _send_plain(message, text: str, *, markup=None) -> None:
    chunks = split_telegram_text(text)
    for index, chunk in enumerate(chunks):
        kwargs: dict = {}
        if index == 0:
            kwargs["do_quote"] = True
        if markup is not None and index == len(chunks) - 1:
            kwargs["reply_markup"] = markup
        try:
            await message.reply_text(chunk, **kwargs)
        except Exception as exc:  # noqa: BLE001
            logger.error("failed to send follow-up notice (%s)", type(exc).__name__)
            break


async def followup_handler(update, context, *, from_prompt: bool = False) -> None:
    """Answer a follow-up in the current session (reply-based or plain).

    ``from_prompt`` is True for the reply to the ``Lanjut`` prompt: the message replies to
    the prompt, not to an answer, so the reply-target check is skipped.
    """
    message = update.effective_message
    if message is None:
        return
    bot_data = context.application.bot_data
    store = bot_data["store"]
    settings = bot_data["settings"]
    now = datetime.now(LOCAL_TZ)
    idle = settings.followup_idle_minutes
    text = message.text or ""

    if text.startswith("/"):
        await _send_plain(message, texts.FOLLOWUP_ENDED)
        return
    target = _reply_target_id(message)
    if (
        not from_prompt
        and target is not None
        and store.answer_message_state(target, now, idle) is not AnswerState.ACTIVE
    ):
        await _send_plain(message, texts.FOLLOWUP_ENDED)
        return
    session = store.get_ask_session(now, idle)
    if session is None:
        await _send_plain(message, texts.FOLLOWUP_ENDED)
        return

    failure = session_ui.failure_markup()
    turns = budget_turns(
        window_turns(store.get_turns(session.session_id), settings.followup_max_turns)
    )
    router = bot_data["router"]
    streamer = make_streamer(
        bot_data, session_ui.get_bot(context, message), getattr(message, "chat_id", None)
    )
    try:
        if streamer is not None:
            await streamer.start()
            await streamer.status(copy.STREAM_STATUS_SEARCHING)
        standalone = await rewrite_query(router, turns, text)

        retrieval = await retrieve(
            standalone, bot_data["hindsight"], explicit=session.bank_id
        )
        extra = _lms_extra(bot_data, f"{text} {standalone}")
        if retrieval.status != "ok" and not (
            extra and retrieval.status in ("no_results", "hindsight_down")
        ):
            await _send_plain(message, retrieval_notice(retrieval), markup=failure)
            return

        if streamer is not None:
            await streamer.status(copy.STREAM_STATUS_COMPOSING)
        try:
            answer = await generate_answer(
                text,
                retrieval.facts,
                router,
                history=turns,
                standalone=standalone,
                extra_context=extra,
                on_delta=streamer.on_delta if streamer is not None else None,
            )
        except AIUnavailable:
            await _send_plain(message, texts.ASK_AI_UNAVAILABLE, markup=failure)
            return
    finally:
        if streamer is not None:
            await streamer.finish()

    reply = render_ask_html(answer, _source_banks(retrieval.facts))
    previous_last = store.last_answer_message_id(session.session_id)
    message_ids = await send_answer(
        message, reply, markup=session_ui.answer_markup(session.session_id, answer)
    )
    if not message_ids:
        return
    qid = getattr(message, "message_id", None)
    try:
        store.append_turn(
            session.session_id,
            text,
            answer,
            message_ids,
            to_local_iso(datetime.now(LOCAL_TZ)),
            settings.followup_max_turns,
            question_message_id=qid if isinstance(qid, int) else None,
        )
    except Exception as exc:  # noqa: BLE001 - the answer was already sent
        logger.error("failed to save follow-up turn (%s)", type(exc).__name__)
        return
    if previous_last is not None and previous_last not in message_ids:
        await session_ui.strip_buttons(
            session_ui.get_bot(context, message),
            getattr(message, "chat_id", None),
            previous_last,
        )


async def reopen_handler(update, context) -> None:
    """Reply to an answer of an ended session: open a new session seeded with it."""
    message = update.effective_message
    if message is None:
        return
    bot_data = context.application.bot_data
    store = bot_data["store"]
    settings = bot_data["settings"]
    now = datetime.now(LOCAL_TZ)
    idle = settings.followup_idle_minutes
    text = message.text or ""

    replied = getattr(message, "reply_to_message", None)
    reply_context = (getattr(replied, "text", None) or "")[:REOPEN_CONTEXT_CHARS]
    replied_id = _reply_target_id(message)
    if text.startswith("/") or not reply_context.strip() or replied_id is None:
        await _send_plain(message, texts.FOLLOWUP_ENDED)
        return

    record = store.get_answer_record(replied_id)
    bank_id = record.bank_id if record is not None else None
    seed = Turn(0, texts.REOPEN_SEED_QUESTION, reply_context)
    turns = budget_turns([seed])
    router = bot_data["router"]
    standalone = await rewrite_query(router, turns, text)

    retrieval = await retrieve(standalone, bot_data["hindsight"], explicit=bank_id)
    if retrieval.status != "ok":
        await _send_plain(message, retrieval_notice(retrieval))
        return
    try:
        answer = await generate_answer(
            text, retrieval.facts, router, history=turns, standalone=standalone
        )
    except AIUnavailable:
        await _send_plain(message, texts.ASK_AI_UNAVAILABLE)
        return

    previous = store.get_ask_session(now, idle)
    previous_last = (
        store.last_answer_message_id(previous.session_id) if previous is not None else None
    )
    await _send_plain(message, texts.SESSION_REOPENED)
    reply = render_ask_html(answer, _source_banks(retrieval.facts))
    message_ids = await send_answer(message, reply, hint=True)
    if not message_ids:
        return
    qid = getattr(message, "message_id", None)
    try:
        session = store.open_ask_session(
            bank_id,
            seed.question,
            reply_context,
            [replied_id],
            to_local_iso(datetime.now(LOCAL_TZ)),
            settings.followup_max_turns,
        )
        store.append_turn(
            session.session_id,
            text,
            answer,
            message_ids,
            to_local_iso(datetime.now(LOCAL_TZ)),
            settings.followup_max_turns,
            question_message_id=qid if isinstance(qid, int) else None,
        )
    except Exception as exc:  # noqa: BLE001 - the answer was already sent
        logger.error("failed to reopen ask session (%s)", type(exc).__name__)
        return
    bot = session_ui.get_bot(context, message)
    chat_id = getattr(message, "chat_id", None)
    await session_ui.attach_buttons(
        bot, chat_id, message_ids[-1], session_ui.answer_markup(session.session_id, answer)
    )
    if previous_last is not None and previous_last not in message_ids:
        await session_ui.strip_buttons(bot, chat_id, previous_last)


async def selesai_command(update, context) -> None:
    message = update.effective_message
    if message is None:
        return
    bot_data = context.application.bot_data
    settings = bot_data.get("settings")
    existed, last_id = session_ui.end_session(
        bot_data["store"],
        datetime.now(LOCAL_TZ),
        getattr(settings, "followup_idle_minutes", None),
    )
    if not existed:
        await message.reply_text(texts.FOLLOWUP_NONE)
        return
    await message.reply_text(texts.FOLLOWUP_CLOSED, disable_notification=True)
    await session_ui.strip_buttons(
        session_ui.get_bot(context, message), getattr(message, "chat_id", None), last_id
    )