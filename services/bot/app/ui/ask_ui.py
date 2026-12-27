"""Answer keyboard, continue prompt and bank picker of an ``/ask`` answer.

Callback data (ASCII, well under 64 bytes), all handled by ``session_ui.session_callback``:

  aq:c:<sid8>        continue: open a ForceReply prompt (kind ``followup``, ref ``sid8``)
  aq:b:<sid8>        open the bank picker (the keyboard of the answer message is replaced)
  aq:s:<sid8>:<tok>  set the session bank; ``tok`` is the first 8 hex characters of
                     ``sha1(bank_id)`` or ``_`` for all banks
  aq:r:<sid8>        back from the picker to the answer keyboard
  aq:e:<sid8>        end the session (unchanged)
  aq:n:<sid8>        save the question as a note (unchanged)

The module-level ``register_prompt_handler`` call registers the ``followup`` prompt handler
as an import side effect. ``app.memory.session_ui`` imports this module, so importing the
session buttons is enough.

Question and answer text are never logged.
"""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime
from typing import Any, Iterable, Sequence

from telegram import InlineKeyboardMarkup
from telegram.constants import InlineKeyboardButtonLimit

from app import texts
from app.store import LOCAL_TZ
from app.telegram_format import (
    markdown_to_telegram_html,
    strip_sumber_lines,
    telegram_html_to_plain,
)
from app.ui import copy
from app.ui.kit import PRIMARY, btn, copy_btn, markup, rows
from app.ui.prompts import ask_for_input, register_prompt_handler

logger = logging.getLogger(__name__)

SID_LEN = 8
TOKEN_LEN = 8
ALL_BANKS_TOKEN = "_"
MAX_PICKER_BANKS = 12
PICKER_PER_ROW = 3
MAX_PICKER_LABEL = 20
FOLLOWUP_KIND = "followup"

_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+")
_SPACE_RE = re.compile(r"\s+")


def sid8(session_id: str) -> str:
    return session_id[:SID_LEN]


def cb_continue(session_id: str) -> str:
    return f"aq:c:{sid8(session_id)}"


def cb_bank(session_id: str) -> str:
    return f"aq:b:{sid8(session_id)}"


def cb_restore(session_id: str) -> str:
    return f"aq:r:{sid8(session_id)}"


def cb_end(session_id: str) -> str:
    return f"aq:e:{sid8(session_id)}"


def cb_note(session_id: str) -> str:
    return f"aq:n:{sid8(session_id)}"


def cb_pick(session_id: str, token: str) -> str:
    return f"aq:s:{sid8(session_id)}:{token}"


def bank_token(bank_id: str) -> str:
    """First 8 hex characters of ``sha1(bank_id)``. Identifies a bank in callback data."""
    return hashlib.sha1(bank_id.encode("utf-8")).hexdigest()[:TOKEN_LEN]  # noqa: S324


def resolve_bank_token(token: str, banks: Iterable[str]) -> str | None:
    """Return the bank whose token is ``token``, or None when none matches."""
    for bank in banks:
        if bank_token(bank) == token:
            return bank
    return None


def copy_summary(answer_markdown: str) -> str:
    """First sentences of the plain answer, at most ``MAX_COPY_TEXT`` characters.

    Returns "" when the answer has no text.
    """
    limit = InlineKeyboardButtonLimit.MAX_COPY_TEXT
    html_text = markdown_to_telegram_html(strip_sumber_lines(answer_markdown or ""))
    plain = _SPACE_RE.sub(" ", telegram_html_to_plain(html_text)).strip()
    if not plain:
        return ""
    summary = ""
    for sentence in _SENTENCE_END_RE.split(plain):
        candidate = f"{summary} {sentence}".strip()
        if len(candidate) > limit:
            break
        summary = candidate
    return summary or plain[:limit].strip()


def answer_keyboard(session_id: str, answer_markdown: str = "") -> InlineKeyboardMarkup:
    """Keyboard of the last message of an answer.

    ``answer_markdown`` feeds the ``Salin Ringkas`` button; the button is left out when the
    answer has no text.
    """
    last_row = [btn(copy.ASK_BTN_END, cb_end(session_id))]
    summary = copy_summary(answer_markdown)
    if summary:
        last_row.append(copy_btn(copy.ASK_BTN_COPY, summary))
    return markup(
        [
            [
                btn(copy.ASK_BTN_CONTINUE, cb_continue(session_id), style=PRIMARY),
                btn(copy.ASK_BTN_BANK, cb_bank(session_id)),
            ],
            [btn(copy.ASK_BTN_SAVE, cb_note(session_id))],
            last_row,
        ]
    )


def _picker_label(name: str, selected: bool) -> str:
    label = f"✓ {name}" if selected else name
    return label[:MAX_PICKER_LABEL]


def picker_keyboard(
    session_id: str, banks: Sequence[str], current_bank: str | None
) -> tuple[InlineKeyboardMarkup, int]:
    """Bank picker. Returns the keyboard and the number of banks shown (at most 12)."""
    shown = list(banks)[:MAX_PICKER_BANKS]
    all_label = copy.ASK_BTN_ALL_BANKS
    if current_bank is None:
        all_label = f"✓ {all_label}"
    grid = [[btn(all_label, cb_pick(session_id, ALL_BANKS_TOKEN))]]
    grid.extend(
        rows(
            [
                btn(_picker_label(bank, bank == current_bank), cb_pick(session_id, bank_token(bank)))
                for bank in shown
            ],
            PICKER_PER_ROW,
        )
    )
    grid.append([btn(copy.BACK, cb_restore(session_id))])
    return markup(grid), len(shown)


async def _set_markup(bot: Any, chat_id: Any, message_id: Any, reply_markup: Any) -> None:
    """Replace the keyboard of a message. Never raises."""
    if bot is None or chat_id is None or not isinstance(message_id, int):
        return
    try:
        await bot.edit_message_reply_markup(
            chat_id=chat_id, message_id=message_id, reply_markup=reply_markup
        )
    except Exception as exc:  # noqa: BLE001 - not modified / not found / old message
        logger.info("could not change buttons (%s)", type(exc).__name__)


def _summary_source(store: Any, session_id: str, message_id: Any) -> str:
    """Stored answer text (markdown) behind the answer message that holds the buttons."""
    try:
        turns = store.get_turns(session_id)
        record = store.get_answer_record(message_id) if isinstance(message_id, int) else None
        if record is not None and record.session_id == session_id and record.turn_seq is not None:
            for turn in turns:
                if turn.seq == record.turn_seq:
                    return turn.answer
        return turns[-1].answer if turns else ""
    except Exception as exc:  # noqa: BLE001 - the copy button is optional
        logger.info("could not read answer for summary (%s)", type(exc).__name__)
        return ""


async def _restore_answer_keyboard(
    bot: Any, chat_id: Any, message_id: Any, store: Any, session_id: str
) -> None:
    keyboard = answer_keyboard(session_id, _summary_source(store, session_id, message_id))
    await _set_markup(bot, chat_id, message_id, keyboard)


async def _available_banks(bot_data: Any) -> list[str]:
    """Banks the picker may offer: discovered, valid and allowed. Never raises."""
    from app.memory.ask import _discover_available
    from app.memory.hindsight import BankNotAllowed, is_valid_bank_id

    reader = bot_data.get("hindsight")
    if reader is None:
        return []
    banks: list[str] = []
    for bank in await _discover_available(reader):
        if not is_valid_bank_id(bank) or bank in banks:
            continue
        try:
            reader.assert_bank_allowed(bank)
        except BankNotAllowed:
            continue
        except Exception:  # noqa: BLE001
            continue
        banks.append(bank)
    return banks


async def handle_continue(
    query: Any, bot: Any, chat_id: Any, store: Any, session: Any
) -> None:
    """``aq:c``: ask for the follow-up question with a ForceReply prompt."""
    await query.answer()
    if bot is None or chat_id is None:
        return
    await ask_for_input(
        bot,
        chat_id,
        copy.ASK_FOLLOWUP_PROMPT,
        FOLLOWUP_KIND,
        sid8(session.session_id),
        copy.ASK_FOLLOWUP_PLACEHOLDER,
        store=store,
    )


async def handle_bank_picker(
    query: Any, bot: Any, chat_id: Any, message_id: Any, bot_data: Any, session: Any
) -> None:
    """``aq:b``: replace the keyboard of the answer with the bank picker."""
    banks = await _available_banks(bot_data)
    keyboard, shown = picker_keyboard(session.session_id, banks, session.bank_id)
    note = (
        copy.ASK_BANK_PICKER_MORE.format(shown=shown, total=len(banks))
        if len(banks) > shown
        else (copy.ASK_BANK_PICKER_EMPTY if not banks else None)
    )
    await query.answer(note)
    await _set_markup(bot, chat_id, message_id, keyboard)


async def handle_pick(
    query: Any,
    bot: Any,
    chat_id: Any,
    message_id: Any,
    bot_data: Any,
    session: Any,
    token: str,
) -> None:
    """``aq:s``: set the bank of the session, toast the choice, restore the answer keyboard."""
    store = bot_data["store"]
    if token == ALL_BANKS_TOKEN:
        bank: str | None = None
    else:
        bank = resolve_bank_token(token, await _available_banks(bot_data))
        if bank is None:
            await query.answer(copy.ASK_BANK_GONE)
            return
    if not store.set_session_bank(session.session_id, bank):
        await query.answer(texts.SESSION_BUTTON_STALE)
        return
    toast = copy.ASK_BANK_PICKED_ALL if bank is None else copy.ASK_BANK_PICKED.format(bank=bank)
    await query.answer(toast)
    await _restore_answer_keyboard(bot, chat_id, message_id, store, session.session_id)


async def handle_restore(
    query: Any, bot: Any, chat_id: Any, message_id: Any, store: Any, session: Any
) -> None:
    """``aq:r``: leave the picker without changing the bank."""
    await query.answer()
    await _restore_answer_keyboard(bot, chat_id, message_id, store, session.session_id)


async def followup_prompt_handler(update: Any, context: Any, ref: str) -> None:
    """Reply to the ``💬 Lanjut`` prompt: answer it as a follow-up in the current session."""
    from app.memory import followup

    message = getattr(update, "effective_message", None)
    if message is None:
        return
    bot_data = context.application.bot_data
    store = bot_data["store"]
    settings = bot_data["settings"]
    session = store.get_ask_session(datetime.now(LOCAL_TZ), settings.followup_idle_minutes)
    if session is None or sid8(session.session_id) != ref:
        await followup._send_plain(message, texts.FOLLOWUP_ENDED)
        return
    await followup.followup_handler(update, context, from_prompt=True)


def register_ask_prompts() -> None:
    """Register the ``followup`` prompt handler (idempotent; also runs on import)."""
    register_prompt_handler(FOLLOWUP_KIND, followup_prompt_handler)


register_ask_prompts()
