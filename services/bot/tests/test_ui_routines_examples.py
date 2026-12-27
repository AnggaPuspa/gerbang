"""Example tests for the routine UI of telegram-ui-overhaul (task 8.1; Req 9, 13)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from app.routines import handlers as h
from app.routines import ui
from app.routines.model import BankScope, Routine, ScheduleSpec
from app.ui import copy, kit
from app.ui import routines_screen as rs
from app.ui.nav import SCREENS, UiContext
from app.ui.prompts import _HANDLERS, get_prompt
from tests.test_routine_handlers import Msg, Query, env, run, upd  # noqa: F401

NOW = datetime(2025, 3, 10, 12, 0, tzinfo=timezone.utc)


def _routine(i: int, name: str, status: str) -> Routine:
    from datetime import time

    return Routine(
        id=i, name=name, kind="reminder",
        schedule=ScheduleSpec("daily", "Asia/Makassar", time(7, 0)),
        purpose="", scope=BankScope(kind="all", banks=()), status=status,
        next_run_at=None, last_run_at=None, last_result=None,
    )


def test_labels_by_status():
    assert ui.list_button_label(_routine(1, "Minum obat", "active")) == "🟢 Minum obat"
    assert ui.list_button_label(_routine(2, "Minum obat", "paused")) == "⏸️ Minum obat"
    assert ui.list_button_label(_routine(3, "Minum obat", "done")) == "✅ Minum obat"


def test_long_name_truncated_with_ellipsis_keeping_prefix():
    for status, prefix in (("active", "🟢 "), ("paused", "⏸️ "), ("done", "✅ ")):
        label = ui.list_button_label(_routine(1, "n" * 60, status))
        assert label.startswith(prefix)
        assert label.endswith("…")
        assert len(label) <= 20


def test_list_rows_max_three_and_new_row_last():
    routines = [_routine(i, f"r{i}", "active") for i in range(1, 8)]
    _, rows = ui.render_list(routines, NOW)
    assert all(len(r) <= 3 for r in rows)
    assert rows[-1] == [(copy.ROUTINE_BTN_NEW, "rt:new")]
    assert [d for r in rows[:-1] for _, d in r] == [f"rt:o:{i}" for i in range(1, 8)]


def test_empty_list_still_offers_new():
    _, rows = ui.render_list([], NOW)
    assert rows == [[(copy.ROUTINE_BTN_NEW, "rt:new")]]


def test_parse_new_callback():
    parsed = ui.parse_callback("rt:new")
    assert parsed is not None and parsed.prefix == "rt" and parsed.action == "new"


def test_new_button_is_styled_via_kit():
    markup = ui.to_inline_markup([[(copy.ROUTINE_BTN_NEW, "rt:new")], [("x", "rt:o:1")]])
    assert markup.inline_keyboard[0][0].style == kit.SUCCESS
    assert markup.inline_keyboard[1][0].style is None


class _Bot:
    def __init__(self):
        self.sent: list[dict] = []

    async def send_message(self, **kw):
        self.sent.append(kw)
        return NS(message_id=7000 + len(self.sent))


def test_rt_new_sends_force_reply_and_stores_prompt(env, tmp_path):  # noqa: F811
    from app.store import Store

    store = Store(str(tmp_path / "p.db"))
    try:
        env.ctx.bot = _Bot()
        env.ctx.application.bot_data["store"] = store
        q = Query("rt:new", Msg())
        run(h.routine_callback(upd(query=q), env.ctx))
        sent = env.ctx.bot.sent[0]
        assert sent["reply_markup"].input_field_placeholder == copy.ROUTINE_NEW_PLACEHOLDER
        got = get_prompt(store, 7001, env.clock.now())
        assert got is not None and got[0].kind == "routine_new"
    finally:
        store.close()


def test_prompt_handler_registered():
    assert _HANDLERS["routine_new"] is h._routine_new_prompt_handler


def test_prompt_reply_runs_same_draft_flow_as_baru(env):  # noqa: F811
    text = "tiap hari jam 08:00 WITA ingatkan minum obat"
    run(h.routine_command(upd(Msg("/routine baru " + text)), env.ctx))
    before = len(env.repo.list_drafts()) if hasattr(env.repo, "list_drafts") else None
    reply = Msg(text)
    run(h._routine_new_prompt_handler(upd(reply), env.ctx, ""))
    assert "Draf rutinitas" in reply.sent[0][0]
    if before is not None:
        assert len(env.repo.list_drafts()) == before + 1


def test_prompt_reply_from_other_user_ignored(env):  # noqa: F811
    reply = Msg("tiap hari jam 08:00 WITA minum obat")
    run(h._routine_new_prompt_handler(upd(reply, uid=1), env.ctx, ""))
    assert reply.sent == []


def test_rt_screen_registered_with_back_row(env):  # noqa: F811
    assert "rt" in SCREENS
    screen = asyncio.run(
        SCREENS["rt"](UiContext(env.ctx.application.bot_data, None, NOW), ())
    )
    last = screen.rows[-1]
    assert last[0].callback_data == kit.nv("h")
    assert last[0].text == copy.BACK
    assert any(b.callback_data == "rt:new" for row in screen.rows for b in row)
