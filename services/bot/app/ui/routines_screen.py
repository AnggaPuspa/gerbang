"""Routine list as a navigation Screen (``nv:rt``, opened from the Home_Card).

``nv_callback`` edits the tapped Home_Card into the same list ``/routine`` sends, plus a
``Kembali`` row to ``nv:h``. The buttons inside the list (``rt:``) are handled by
``app.routines.handlers``. Import this module once at startup so ``@screen("rt")`` is
registered.
"""
from __future__ import annotations

from typing import Any

from app.routines import ui as routine_ui
from app.ui import copy, kit
from app.ui.nav import Screen, UiContext, screen

BOT_DATA_REPO = "routine_repo"


def routines_screen(repo: Any, now: Any) -> Screen:
    """The routine list (labeled buttons, ``➕ Baru``) with a back row to the Home_Card."""
    text, rows = routine_ui.render_list(repo.list_routines(), now)
    keyboard = routine_ui.to_buttons(rows)
    keyboard.append([kit.btn(copy.BACK, kit.nv("h"))])
    return Screen(text, keyboard)


@screen("rt")
async def _routines_builder(ctx: UiContext, args: tuple[str, ...]) -> Screen:
    return routines_screen(ctx.bot_data[BOT_DATA_REPO], ctx.now)
