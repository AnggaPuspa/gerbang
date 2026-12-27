"""Home_Card, all-commands screen, recent notes screen and the command menu.

Screens: ``nv:h`` home, ``nv:c`` all commands, ``nv:l`` 5 recent notes, ``nv:q`` ask
prompt. The home buttons also point at ``nv:lm``, ``nv:rt``, ``nv:st`` and ``nv:sx``,
which other modules register.

``nv:q`` design: ``nv_callback`` answers the query once and edits the tapped message.
The ``q`` builder therefore sends the ForceReply prompt itself (kind ``ask``) and returns
an explanatory Screen with a way back, so one tap gives one answered query, one edit and
one prompt. The reply is routed by ``ui_input_handler`` to ``_ask_prompt_handler``, which
runs the same code as ``/ask <question>``.

Logs hold exception type names only.
"""
from __future__ import annotations

import logging
from typing import Any

from telegram import BotCommand

from app.capture.delete import format_last
from app.agent import copy as agent_copy
from app.memory.ask import ask_question
from app.telegram_format import escape_html
from app.ui import copy, kit
from app.ui.nav import Screen, UiContext, screen, send_screen
from app.ui.prompts import ask_for_input, register_prompt_handler

log = logging.getLogger(__name__)

MENU_COMMANDS: list[BotCommand] = [
    BotCommand("menu", copy.CMD_DESC_MENU),
    BotCommand("ask", copy.CMD_DESC_ASK),
    BotCommand("catat", copy.CMD_DESC_CATAT),
    BotCommand("tugas", copy.CMD_DESC_TUGAS),
    BotCommand("routine", copy.CMD_DESC_ROUTINE),
    BotCommand("help", copy.CMD_DESC_HELP),
]

ASK_KIND = "ask"


async def register_bot_commands(application: Any) -> None:
    """Register the command menu (default scope, no language). Fails soft."""
    try:
        await application.bot.set_my_commands(MENU_COMMANDS)
    except Exception as exc:  # noqa: BLE001 - startup must continue
        log.warning("set_my_commands failed: %s", type(exc).__name__)


# --- screens ----------------------------------------------------------------


def _back_home() -> list[list[Any]]:
    return [[kit.btn(copy.BACK, kit.nv("h"))]]


def home_screen() -> Screen:
    """The Home_Card: title, one-line description and the 2-column grid."""
    grid = [
        [kit.btn(copy.HOME_ASK, kit.nv("q")), kit.btn(copy.HOME_LAST, kit.nv("l"))],
        [kit.btn(copy.HOME_LMS, kit.nv("lm")), kit.btn(copy.HOME_ROUTINES, kit.nv("rt"))],
        [kit.btn(copy.HOME_STUDY, kit.nv("st")), kit.btn(copy.HOME_STATUS, kit.nv("sx"))],
        [kit.btn(copy.HOME_ALL_COMMANDS, kit.nv("c")), kit.btn(agent_copy.BTN_NEW_CHAT, "ag:new")],
    ]
    return Screen(copy.HOME_TEXT, grid)


def commands_screen() -> Screen:
    return Screen(copy.ALL_COMMANDS_TEXT, _back_home())


def last_screen(store: Any) -> Screen:
    """The 5 latest notes, same data and text as ``/last``, HTML-escaped."""
    return Screen(escape_html(format_last(store.last_captures(5))), _back_home())


@screen("h")
async def _home_builder(ctx: UiContext, args: tuple[str, ...]) -> Screen:
    return home_screen()


@screen("c")
async def _commands_builder(ctx: UiContext, args: tuple[str, ...]) -> Screen:
    return commands_screen()


@screen("l")
async def _last_builder(ctx: UiContext, args: tuple[str, ...]) -> Screen:
    return last_screen(ctx.bot_data["store"])


@screen("q")
async def _ask_builder(ctx: UiContext, args: tuple[str, ...]) -> Screen:
    if ctx.chat_id is None or ctx.bot is None:
        raise ValueError("no chat to prompt")
    store = ctx.bot_data.get("store") if hasattr(ctx.bot_data, "get") else None
    await ask_for_input(
        ctx.bot,
        ctx.chat_id,
        copy.ASK_PROMPT_TEXT,
        ASK_KIND,
        "",
        copy.ASK_PROMPT_PLACEHOLDER,
        store=store,
        now=ctx.now,
    )
    return Screen(copy.ASK_PROMPT_SCREEN, _back_home())


# --- prompt handler ---------------------------------------------------------


async def _ask_prompt_handler(update: Any, context: Any, ref: str) -> None:
    """Reply to the ask prompt: same pipeline as ``/ask <question>``."""
    message = update.effective_message
    if message is None:
        return
    await ask_question(update, context, message.text or "")


register_prompt_handler(ASK_KIND, _ask_prompt_handler)


# --- command handlers -------------------------------------------------------


async def _send_home(update: Any, context: Any) -> None:
    message = update.effective_message
    if message is None:
        return
    await send_screen(message, home_screen())


async def start_command(update: Any, context: Any) -> None:
    """``/start``: send the Home_Card."""
    await _send_home(update, context)


async def menu_command(update: Any, context: Any) -> None:
    """``/menu``: send the Home_Card."""
    await _send_home(update, context)


async def help_command(update: Any, context: Any) -> None:
    """``/help``: send the Home_Card."""
    await _send_home(update, context)


async def unknown_command(update: Any, context: Any) -> None:
    """Unknown ``/command``: one line pointing to ``/menu``."""
    message = update.effective_message
    if message is None:
        return
    await message.reply_text(copy.UNKNOWN_COMMAND_HINT)
