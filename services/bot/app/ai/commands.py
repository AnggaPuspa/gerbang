"""AI-related command handlers (``/model``)."""
from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from app import texts
from app.ai.openrouter import OpenRouterRouter, RouterStatus

# Key under which the shared OpenRouterRouter is stored in ``application.bot_data``.
ROUTER_KEY = "router"


def format_model_status(status: RouterStatus) -> str:
    """Render router status. Contains model names and counts only, never keys."""
    if not status.configured:
        return texts.AI_NOT_CONFIGURED
    lines = [texts.MODEL_HEADER, texts.MODEL_CHAIN_TITLE]
    lines += [f"{i}. {m}" for i, m in enumerate(status.models, 1)]
    lines.append(
        texts.MODEL_KEYS_HEALTHY.format(healthy=status.healthy_keys, total=status.total_keys)
    )
    lines.append(
        texts.MODEL_LAST_SUCCESS.format(
            model=status.last_success_model or texts.MODEL_NO_SUCCESS_YET
        )
    )
    return "\n".join(lines)


async def model_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle ``/model``: read-only router status."""
    message = update.effective_message
    if message is None:
        return
    router: OpenRouterRouter | None = context.application.bot_data.get(ROUTER_KEY)
    if router is None:
        await message.reply_text(texts.AI_NOT_CONFIGURED)
        return
    # Lazy imports: the hub imports this module for format_model_status.
    from app.ui.nav import send_screen
    from app.ui.status_hub import build_status_screen

    await send_screen(message, await build_status_screen(context.application.bot_data))
