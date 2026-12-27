"""Status and Model screen (``nv:sx``) and the Quiet_Mode toggle (``nv:sx:q``).

One Screen carries the content of ``/status`` (pipeline checks) and ``/model``
(OpenRouter chain). ``/status`` and ``/model`` open this same Screen through
``build_status_screen`` and ``send_screen``.

Layout (at most 3 zones): bold title, body (status lines, then the model block in
an expandable quote), italic note that explains Mode Senyap.

Callback data owned here, all through ``nv_callback``:

- ``nv:sx``    build the Screen (also the Refresh button, edits in place).
- ``nv:sx:q``  flip Quiet_Mode, then build the Screen again.

Each status check keeps its own soft failure (``collect_status``): an unreadable
source shows as ``tidak terbaca``. Logs hold exception type names only.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from app import texts
from app.ai.commands import ROUTER_KEY, format_model_status
from app.monitor.status import collect_status, format_status
from app.telegram_format import escape_html
from app.ui import copy, kit
from app.ui.nav import Screen, UiContext, screen
from app.ui.prompts import is_quiet, set_quiet

log = logging.getLogger(__name__)

SX_KEY = "sx"
SX_QUIET = "q"


def status_screen(status_text: str, model_text: str, *, model_configured: bool, quiet: bool) -> Screen:
    """Pure builder. ``status_text`` and ``model_text`` are plain text (escaped here)."""
    model = escape_html(model_text)
    if model_configured:
        model = f"<blockquote expandable>{model}</blockquote>"
    text = (
        f"<b>{copy.STATUS_HUB_TITLE}</b>\n"
        f"{escape_html(status_text)}\n"
        f"{model}\n"
        f"<i>{copy.STATUS_HUB_QUIET_NOTE}</i>"
    )
    if quiet:
        quiet_button = kit.btn(copy.STATUS_HUB_QUIET_ON, kit.nv(SX_KEY, SX_QUIET), style=kit.SUCCESS)
    else:
        quiet_button = kit.btn(copy.STATUS_HUB_QUIET_OFF, kit.nv(SX_KEY, SX_QUIET))
    rows = [
        [kit.btn(copy.REFRESH, kit.nv(SX_KEY))],
        [quiet_button],
        [kit.btn(copy.BACK, kit.nv("h"))],
    ]
    return Screen(text, rows)


async def build_status_screen(bot_data: Mapping[str, Any], *, now: datetime | None = None) -> Screen:
    """Collect status and model info from ``bot_data`` and build the Screen."""
    store = bot_data["store"]
    router = bot_data.get(ROUTER_KEY)
    status = await collect_status(
        settings=bot_data["settings"],
        store=store,
        hindsight=bot_data["hindsight"],
        router=router,
        now=now,
    )
    model_text, configured = texts.AI_NOT_CONFIGURED, False
    if router is not None:
        try:
            router_status = router.status()
            model_text, configured = format_model_status(router_status), router_status.configured
        except Exception as exc:  # noqa: BLE001 - the model block must not hide the status
            log.warning("model status failed: %s", type(exc).__name__)
            model_text = texts.STATUS_OPENROUTER_UNREADABLE
    return status_screen(
        format_status(status), model_text, model_configured=configured, quiet=is_quiet(store)
    )


@screen(SX_KEY)
async def _status_builder(ctx: UiContext, args: tuple[str, ...]) -> Screen:
    if args == (SX_QUIET,):
        store = ctx.bot_data["store"]
        set_quiet(store, not is_quiet(store))
    return await build_status_screen(ctx.bot_data)
