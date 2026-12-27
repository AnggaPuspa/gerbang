"""Telegram handlers for /routine, the rt: and rd: callbacks and Edit_Prompt replies.

Requirements 10.1, 10.7, 10.8, 10.11, 11.1-11.7, 13.1, 14.1-14.4, 15.1, 15.5,
16.1-16.7, 17.1-17.4, 18.1, 18.3, 18.4, 34.6.

Dependencies come from ``application.bot_data``: ``settings``, ``routine_repo``,
``routine_engine``, ``routine_runner``, ``hindsight``, ``router`` and an optional
``clock``. Wiring happens in ``app/main.py`` (task 16.1).

Untrusted text (names, purposes, bank ids, user input) is escaped before it goes
into a Telegram HTML message. Message text is never logged.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any

from telegram import ForceReply, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

from app import texts
from app.clock import SystemClock
from app.memory.ask import _discover_available
from app.routines import ui
from app.routines.model import (
    NAME_MAX_LEN,
    PURPOSE_MAX_LEN,
    BankScope,
    Routine,
    RoutineDraft,
    validate_routine,
)
from app.routines.parser import (
    AIUnavailableNotice,
    Draft,
    NeedsHelp,
    PastTime,
    UnknownBank,
    parse_routine_with_assist,
    parse_schedule_text,
)
from app.routines.repo import RoutineLimitError, RoutineValidationError
from app.routines.schedule import next_occurrence, resolve_local
from app.telegram_format import escape_html
from app.ui import copy as ui_copy
from app.ui.prompts import ask_for_input, register_prompt_handler

logger = logging.getLogger(__name__)

BOT_DATA_REPO = "routine_repo"
BOT_DATA_ENGINE = "routine_engine"
BOT_DATA_RUNNER = "routine_runner"
BOT_DATA_CLOCK = "clock"
NEW_PROMPT_KIND = "routine_new"

_COMMAND_RE = re.compile(r"^/routine(?:@\w+)?(?:\s+(.*))?$", re.DOTALL)
_BARU_RE = re.compile(r"^baru(?:\s+(.*))?$", re.DOTALL | re.IGNORECASE)
_ALL_RE = re.compile(r"^(?:semua|seluruh|all)(?:\s+banks?)?$", re.IGNORECASE)
_BANK_SPLIT_RE = re.compile(r"\s*(?:,|;|\bdan\b|\n)\s*|\s+", re.IGNORECASE)

# ui field code -> routine_prompt.field
_FIELD_NAMES = {"j": "schedule", "p": "purpose", "b": "banks", "n": "name"}
_CODE_OF = {v: k for k, v in _FIELD_NAMES.items()}

USAGE = (
    texts.ROUTINE_USAGE
    + "\nContoh lain: besok jam 09:30 ingatkan cek deployment"
)


# --------------------------------------------------------------------------
# Plumbing
# --------------------------------------------------------------------------

def _data(context: ContextTypes.DEFAULT_TYPE) -> Any:
    return context.application.bot_data


def _now(context: ContextTypes.DEFAULT_TYPE) -> datetime:
    clock = _data(context).get(BOT_DATA_CLOCK) or SystemClock()
    return clock.now()


def _allowed(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user = getattr(update, "effective_user", None)
    allowed = getattr(_data(context).get("settings"), "allowed_user_id", None)
    return user is not None and allowed is not None and user.id == allowed


async def _reply(message: Any, text: str, rows: ui.Rows | None = None, **kwargs: Any) -> Any:
    return await message.reply_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=ui.to_inline_markup(rows) if rows else None,
        **kwargs,
    )


async def _edit(query: Any, text: str, rows: ui.Rows | None = None) -> None:
    """Edit the callback's message in place; 'not modified' is not an error."""
    try:
        await query.edit_message_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=ui.to_inline_markup(rows) if rows else None,
        )
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            logger.warning("routine edit failed (%s)", type(exc).__name__)
    except TelegramError as exc:
        logger.warning("routine edit failed (%s)", type(exc).__name__)


def _notice(text: str) -> str:
    return escape_html(text)


async def _banks(context: ContextTypes.DEFAULT_TYPE) -> tuple[str, ...]:
    reader = _data(context).get("hindsight")
    if reader is None:
        return ()
    return tuple(await _discover_available(reader))


def _tz(context: ContextTypes.DEFAULT_TYPE) -> str:
    return _data(context)["settings"].tz


# --------------------------------------------------------------------------
# /routine
# --------------------------------------------------------------------------

def _list_view(context: ContextTypes.DEFAULT_TYPE, now: datetime) -> tuple[str, ui.Rows]:
    return ui.render_list(_data(context)[BOT_DATA_REPO].list_routines(), now)


async def routine_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None or not _allowed(update, context):
        return
    m = _COMMAND_RE.match((message.text or "").strip())
    rest = ((m.group(1) if m else "") or "").strip()
    now = _now(context)
    if not rest:
        text, rows = _list_view(context, now)
        await _reply(message, text, rows)
        return
    baru = _BARU_RE.match(rest)
    if baru is None or not (baru.group(1) or "").strip():
        await _reply(message, _notice(USAGE))
        return
    await _create_draft_from_text(message, context, baru.group(1).strip(), now)


async def _parse_text(context: ContextTypes.DEFAULT_TYPE, text: str, now: datetime):
    banks = await _banks(context)
    result = await parse_routine_with_assist(
        text, now, _tz(context), banks, _data(context).get("router")
    )
    return result, banks


def _unknown_bank_text(name: str, banks: tuple[str, ...]) -> str:
    listed = ", ".join(escape_html(b) for b in banks) or escape_html(texts.ROUTINE_NO_BANKS)
    return (
        f"Bank “{escape_html(name)}” nggak dikenal atau nggak boleh dibaca.\n"
        f"Bank yang tersedia: {listed}"
    )


def _parse_failure_text(result: Any, banks: tuple[str, ...]) -> str:
    if isinstance(result, PastTime):
        return _notice(texts.ROUTINE_PAST_TIME)
    if isinstance(result, UnknownBank):
        return _unknown_bank_text(result.name, banks)
    if isinstance(result, AIUnavailableNotice):
        return _notice(result.message)
    return _notice(texts.ROUTINE_PARSE_FAILED + "\n" + USAGE)


async def _create_draft_from_text(
    message: Any, context: ContextTypes.DEFAULT_TYPE, text: str, now: datetime
) -> None:
    result, banks = await _parse_text(context, text, now)
    if not isinstance(result, Draft):
        await _reply(message, _parse_failure_text(result, banks))
        return
    repo = _data(context)[BOT_DATA_REPO]
    draft = repo.create_draft(
        result.name, result.kind, result.spec, result.purpose, result.scope, now
    )
    card, rows = ui.render_draft_card(draft, now)
    sent = await _reply(message, card, rows)
    repo.update_draft(draft.id, now, card_message_id=sent.message_id)


# --------------------------------------------------------------------------
# Callbacks
# --------------------------------------------------------------------------

async def routine_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    if not _allowed(update, context):
        await query.answer()
        return
    parsed = ui.parse_callback(query.data or "")
    if parsed is None:
        await query.answer()
        return
    now = _now(context)
    if parsed.prefix == "rd":
        await query.answer()
        await _draft_action(query, context, parsed, now)
        return
    if parsed.action == "new":
        await query.answer()
        await _ask_new_routine(query, context, now)
        return
    if parsed.action == "r":
        await _run_now(query, context, parsed.routine_id, now)
        return
    await query.answer()
    await _routine_action(query, context, parsed, now)


async def _ask_new_routine(query: Any, context: ContextTypes.DEFAULT_TYPE, now: datetime) -> None:
    """``rt:new``: send a ForceReply UI prompt; the reply runs the ``/routine baru`` flow."""
    message = query.message
    chat_id = getattr(message, "chat_id", None)
    bot = getattr(context, "bot", None)
    if chat_id is None or bot is None:
        return
    try:
        await ask_for_input(
            bot,
            chat_id,
            ui_copy.ROUTINE_NEW_PROMPT_TEXT,
            NEW_PROMPT_KIND,
            "",
            ui_copy.ROUTINE_NEW_PLACEHOLDER,
            store=_data(context).get("store"),
            now=now,
        )
    except TelegramError as exc:
        logger.warning("routine new prompt failed (%s)", type(exc).__name__)


async def _show_list(query: Any, context: ContextTypes.DEFAULT_TYPE, now: datetime, notice: str | None = None) -> None:
    text, rows = _list_view(context, now)
    if notice:
        text = _notice(notice) + "\n\n" + text
    await _edit(query, text, rows)


async def _show_card(
    query: Any, routine: Routine, now: datetime, notice: str | None = None
) -> None:
    text, rows = ui.render_routine_card(routine, now)
    if notice:
        text = _notice(notice) + "\n" + text
    await _edit(query, text, rows)


async def _routine_action(
    query: Any, context: ContextTypes.DEFAULT_TYPE, cb: ui.RoutineCallback, now: datetime
) -> None:
    data = _data(context)
    repo = data[BOT_DATA_REPO]
    engine = data[BOT_DATA_ENGINE]
    if cb.action == "l":
        await _show_list(query, context, now)
        return
    routine = repo.get_routine(cb.routine_id)
    if routine is None:
        await _show_list(query, context, now, texts.ROUTINE_NOT_FOUND)
        return

    if cb.action == "o":
        await _show_card(query, routine, now)
    elif cb.action == "p":
        updated = engine.pause(routine.id, now) or routine
        await _show_card(query, updated, now)
    elif cb.action == "a":
        if routine.status != "paused":
            await _show_card(query, routine, now)
            return
        updated = engine.resume(routine.id, now) or routine
        if updated.status == "paused":
            await _show_card(query, updated, now, texts.ROUTINE_RESUME_PAST)
        else:
            await _show_card(query, updated, now)
    elif cb.action == "e":
        text, rows = ui.render_edit_menu(routine)
        await _edit(query, text, rows)
    elif cb.action == "ef":
        await _send_edit_prompt(query, context, routine, cb.field, now)
    elif cb.action == "d":
        text, rows = ui.render_delete_confirm(routine)
        await _edit(query, text, rows)
    elif cb.action == "dy":
        repo.delete_routine(routine.id)
        await _edit(
            query,
            _notice(texts.ROUTINE_DELETED),
            [[(texts.ROUTINE_BUTTON_BACK, ui.cb_list())]],
        )


async def _run_now(
    query: Any, context: ContextTypes.DEFAULT_TYPE, routine_id: int, now: datetime
) -> None:
    data = _data(context)
    routine = data[BOT_DATA_REPO].get_routine(routine_id)
    if routine is None:
        await query.answer()
        await _show_list(query, context, now, texts.ROUTINE_NOT_FOUND)
        return
    started = data[BOT_DATA_RUNNER].request_manual(routine)
    await query.answer(texts.ROUTINE_RUN_STARTED if started else texts.ROUTINE_RUNNING)


async def _send_edit_prompt(
    query: Any,
    context: ContextTypes.DEFAULT_TYPE,
    routine: Routine,
    code: str | None,
    now: datetime,
) -> None:
    if code not in ui.edit_fields_for(routine.kind):
        await _show_card(query, routine, now)
        return
    message = query.message
    if message is None:
        return
    sent = await message.reply_text(
        ui.render_edit_prompt(routine, code, now),
        parse_mode=ParseMode.HTML,
        reply_markup=ForceReply(input_field_placeholder=texts.ROUTINE_PROMPT_PLACEHOLDER),
    )
    _data(context)[BOT_DATA_REPO].put_prompt(
        sent.message_id, "routine", str(routine.id), _FIELD_NAMES[code], now
    )


async def _draft_action(
    query: Any, context: ContextTypes.DEFAULT_TYPE, cb: ui.RoutineCallback, now: datetime
) -> None:
    repo = _data(context)[BOT_DATA_REPO]
    draft_id = cb.draft_id
    if cb.action == "s":
        try:
            saved = repo.save_draft(draft_id, now)
        except RoutineLimitError:
            await _edit(query, _notice(texts.ROUTINE_LIMIT_REACHED))
            return
        except RoutineValidationError:
            await _edit(query, _notice(texts.ROUTINE_SAVE_INVALID))
            return
        if saved is None:
            await _edit(query, _notice(texts.ROUTINE_EXPIRED))
            return
        routine, _created = saved
        text, rows = ui.render_routine_card(routine, now)
        await _edit(query, _notice(texts.ROUTINE_SAVED) + "\n" + text, rows)
    elif cb.action == "x":
        if repo.cancel_draft(draft_id, now):
            await _edit(query, _notice(texts.ROUTINE_DRAFT_CANCELLED))
            return
        existing = repo.get_draft(draft_id)
        if existing is not None and existing.state == "saved":
            await _edit(query, _notice(texts.ROUTINE_DRAFT_ALREADY_SAVED))
        elif existing is not None and existing.state == "cancelled":
            await _edit(query, _notice(texts.ROUTINE_DRAFT_CANCELLED))
        else:
            await _edit(query, _notice(texts.ROUTINE_EXPIRED))
    elif cb.action == "e":
        draft = repo.get_draft(draft_id, now)
        if draft is None or draft.state != "open":
            await _edit(query, _notice(texts.ROUTINE_EXPIRED))
            return
        message = query.message
        if message is None:
            return
        sent = await message.reply_text(
            texts.ROUTINE_DRAFT_EDIT_PROMPT,
            reply_markup=ForceReply(input_field_placeholder=texts.ROUTINE_PROMPT_PLACEHOLDER),
        )
        repo.put_prompt(sent.message_id, "draft", draft_id, "desc", now)


async def _routine_new_prompt_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE, ref: str
) -> None:
    """Reply to the "➕ Baru" prompt: same draft flow as ``/routine baru <text>``."""
    message = update.effective_message
    if message is None or not _allowed(update, context):
        return
    text = (getattr(message, "text", None) or "").strip()
    if not text:
        return
    await _create_draft_from_text(message, context, text, _now(context))


register_prompt_handler(NEW_PROMPT_KIND, _routine_new_prompt_handler)


# --------------------------------------------------------------------------
# Edit_Prompt replies (dispatch route ROUTINE_INPUT)
# --------------------------------------------------------------------------

async def routine_input_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle a reply to an Edit_Prompt. Anything else is ignored (16.5)."""
    message = update.effective_message
    if message is None or not _allowed(update, context):
        return
    reply = getattr(message, "reply_to_message", None)
    text = (getattr(message, "text", None) or "").strip()
    if reply is None or not text:
        return
    repo = _data(context)[BOT_DATA_REPO]
    now = _now(context)
    prompt = repo.get_prompt(reply.message_id)
    if prompt is None or not prompt.is_valid(now):
        await _reply(message, _notice(texts.ROUTINE_PROMPT_EXPIRED))
        return
    if prompt.target_kind == "draft":
        await _apply_draft_edit(message, context, prompt, text, now)
    else:
        await _apply_routine_edit(message, context, prompt, text, now)


async def _apply_draft_edit(
    message: Any, context: ContextTypes.DEFAULT_TYPE, prompt: Any, text: str, now: datetime
) -> None:
    repo = _data(context)[BOT_DATA_REPO]
    old = repo.get_draft(prompt.target_id, now)
    if old is None or old.state != "open":
        repo.delete_prompt(prompt.message_id)
        await _reply(message, _notice(texts.ROUTINE_EXPIRED))
        return
    result, banks = await _parse_text(context, text, now)
    if not isinstance(result, Draft):
        # Invalid: explain, keep the prompt valid for another reply (16.4).
        await _reply(message, _parse_failure_text(result, banks))
        return
    if result.kind == old.kind:
        draft = repo.update_draft(
            old.id, now, name=result.name, schedule=result.spec,
            purpose=result.purpose, scope=result.scope,
        )
    else:
        repo.cancel_draft(old.id, now)
        draft = repo.create_draft(
            result.name, result.kind, result.spec, result.purpose, result.scope, now,
            card_message_id=old.card_message_id,
        )
    if draft is None:
        await _reply(message, _notice(texts.ROUTINE_EXPIRED))
        return
    repo.delete_prompt(prompt.message_id)
    card, rows = ui.render_draft_card(draft, now)
    if old.card_message_id is not None:
        try:
            await context.bot.edit_message_text(
                card,
                chat_id=message.chat_id,
                message_id=old.card_message_id,
                parse_mode=ParseMode.HTML,
                reply_markup=ui.to_inline_markup(rows),
            )
            return
        except TelegramError as exc:
            logger.warning("draft card edit failed (%s)", type(exc).__name__)
    sent = await _reply(message, card, rows)
    repo.update_draft(draft.id, now, card_message_id=sent.message_id)


def _parse_banks(text: str, known: tuple[str, ...]) -> tuple[BankScope | None, str | None]:
    """Return (scope, unknown_name). Both None means nothing usable."""
    flat = " ".join(text.split())
    if _ALL_RE.match(flat):
        return BankScope("all"), None
    by_lower = {b.lower(): b for b in known}
    chosen: list[str] = []
    for token in _BANK_SPLIT_RE.split(flat):
        tok = token.strip().strip("`'\"“”@#.!?:")
        if not tok or tok.lower() in ("bank", "banks", "dari"):
            continue
        real = by_lower.get(tok.lower())
        if real is None:
            return None, tok[:NAME_MAX_LEN]
        if real not in chosen:
            chosen.append(real)
    if not chosen:
        return None, None
    return BankScope("list", tuple(chosen)), None


async def _apply_routine_edit(
    message: Any, context: ContextTypes.DEFAULT_TYPE, prompt: Any, text: str, now: datetime
) -> None:
    data = _data(context)
    repo = data[BOT_DATA_REPO]
    try:
        routine = repo.get_routine(int(prompt.target_id))
    except ValueError:
        routine = None
    if routine is None:
        repo.delete_prompt(prompt.message_id)
        await _reply(message, _notice(texts.ROUTINE_NOT_FOUND))
        return
    code = _CODE_OF.get(prompt.field)
    if code is None or code not in ui.edit_fields_for(routine.kind):
        repo.delete_prompt(prompt.message_id)
        await _reply(message, _notice(texts.ROUTINE_EXPIRED))
        return

    changes: dict[str, Any] = {}
    problem: str | None = None
    if prompt.field == "schedule":
        spec = parse_schedule_text(text, now, _tz(context))
        if spec is None:
            problem = texts.ROUTINE_INVALID_SCHEDULE
        else:
            nxt = next_occurrence(spec, now)
            if spec.kind == "once" and (
                spec.date is None or resolve_local(spec.date, spec.time, spec.tz) <= now
            ):
                problem = texts.ROUTINE_INVALID_PAST
            elif nxt is None:
                problem = texts.ROUTINE_INVALID_SCHEDULE
            else:
                changes["schedule"] = spec
                if routine.status in ("active", "done"):
                    changes["status"] = "active"
                    changes["next_run_at"] = nxt
                else:  # paused stays paused with no next occurrence
                    changes["next_run_at"] = None
    elif prompt.field == "purpose":
        if not text or len(text) > PURPOSE_MAX_LEN:
            problem = texts.ROUTINE_INVALID_PURPOSE
        else:
            changes["purpose"] = text
    elif prompt.field == "name":
        name = " ".join(text.split())
        if not name or len(name) > NAME_MAX_LEN:
            problem = texts.ROUTINE_INVALID_NAME
        else:
            changes["name"] = name
    elif prompt.field == "banks":
        known = await _banks(context)
        scope, unknown = _parse_banks(text, known)
        if unknown is not None:
            await _reply(message, _unknown_bank_text(unknown, known))
            return
        if scope is None:
            problem = texts.ROUTINE_INVALID_BANKS
        else:
            changes["scope"] = scope

    if problem is None and validate_routine(
        changes.get("name", routine.name),
        routine.kind,
        changes.get("schedule", routine.schedule),
        changes.get("purpose", routine.purpose),
        changes.get("scope", routine.scope),
    ):
        problem = texts.ROUTINE_INVALID_PURPOSE if prompt.field == "purpose" else texts.ROUTINE_PARSE_FAILED
    if problem is not None:
        await _reply(message, _notice(problem))  # prompt stays valid (16.4)
        return

    try:
        updated = repo.update_routine(routine.id, now, **changes)
    except RoutineValidationError:
        await _reply(message, _notice(texts.ROUTINE_PARSE_FAILED))
        return
    if updated is None:
        repo.delete_prompt(prompt.message_id)
        await _reply(message, _notice(texts.ROUTINE_NOT_FOUND))
        return
    repo.delete_prompt(prompt.message_id)
    card, rows = ui.render_routine_card(updated, now)
    await _reply(message, _notice(texts.ROUTINE_EDIT_DONE) + "\n" + card, rows)


# --------------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------------

def routine_handlers() -> list:
    """Handlers to register (before the dispatch message handler)."""
    return [
        CommandHandler("routine", routine_command),
        CallbackQueryHandler(routine_callback, pattern=r"^r[td]:"),
    ]


def register_routine_handlers(application: Application) -> None:
    for handler in routine_handlers():
        application.add_handler(handler)
