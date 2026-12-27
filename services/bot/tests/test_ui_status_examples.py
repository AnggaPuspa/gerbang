"""Example tests for app/ui/status_hub.py: Status and Model screen, refresh, Quiet_Mode toggle,
and the /status and /model commands opening the same Screen.

Validates: Requirements 8.1, 8.2, 8.3, 8.4, 12.1, 13.5
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import texts
from app.ai import commands as ai_commands
from app.ai.openrouter import RouterStatus
from app.monitor import status as monitor_status
from app.monitor.health import CheckResult
from app.store import Store
from app.ui import copy, kit, nav, status_hub
from app.ui.prompts import is_quiet, set_quiet
from tests.conftest import FakeMessage, FakeQuery, assert_keyboard_ok


def _run(coro):
    return asyncio.run(coro)


class StatusRouter:
    def __init__(self, status: RouterStatus) -> None:
        self._status = status

    def status(self) -> RouterStatus:
        return self._status


def _router(models=("model-a", "model-b")) -> StatusRouter:
    return StatusRouter(RouterStatus(True, tuple(models), 3, 2, models[0], 1.0))


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


@pytest.fixture(autouse=True)
def _registry():
    saved = dict(nav.SCREENS)
    nav.SCREENS["sx"] = status_hub._status_builder
    yield
    nav.SCREENS.clear()
    nav.SCREENS.update(saved)


@pytest.fixture(autouse=True)
def _checks(monkeypatch):
    """No network: both health checks answer OK unless a test overrides them."""

    async def hindsight_ok(reader):
        return CheckResult("hindsight_health", True)

    async def http_ok(name, url, **kw):
        return CheckResult(f"{name}_health", True)

    monkeypatch.setattr(monitor_status, "check_hindsight_health", hindsight_ok)
    monkeypatch.setattr(monitor_status, "check_http_health", http_ok)


def _bot_data(store, tmp_path, router="default"):
    data = {
        "store": store,
        "settings": SimpleNamespace(
            bridge_db_path=str(tmp_path / "missing.db"),
            ingest_stuck_minutes=30,
            drive_mcp_health_url="http://drive.invalid/health",
        ),
        "hindsight": object(),
    }
    if router == "default":
        router = _router()
    if router is not None:
        data["router"] = router
    return data


def _context(data):
    return SimpleNamespace(application=SimpleNamespace(bot_data=data), bot_data=data, bot=None)


def _tap(data_str, ctx, *, message_id=1):
    message = FakeMessage(message_id=message_id)
    query = FakeQuery(data_str, message)
    update = SimpleNamespace(callback_query=query, effective_message=message)
    _run(nav.nv_callback(update, ctx))
    return query, message


def _callbacks(rows):
    return [[b.callback_data for b in row] for row in rows]


def _labels(rows):
    return [[b.text for b in row] for row in rows]


# --- screen content -------------------------------------------------------------------
def test_screen_has_status_and_model_content(store, tmp_path):
    scr = _run(status_hub.build_status_screen(_bot_data(store, tmp_path)))
    assert scr.parse_mode == "HTML"
    assert scr.text.startswith(f"<b>{copy.STATUS_HUB_TITLE}</b>\n")
    # /status content
    assert "📊 Status" in scr.text
    assert texts.STATUS_HINDSIGHT_OK in scr.text
    assert texts.STATUS_DRIVE_OK in scr.text
    assert "Ingest notes: tidak terbaca" in scr.text
    # /model content inside one expandable quote
    assert "<blockquote expandable>" in scr.text and scr.text.count("</blockquote>") == 1
    quote = scr.text.split("<blockquote expandable>")[1].split("</blockquote>")[0]
    assert texts.MODEL_HEADER in quote and "1. model-a" in quote and "2. model-b" in quote
    assert "Key sehat: 2/3" in quote
    # italic note is the last zone
    assert scr.text.endswith(f"<i>{copy.STATUS_HUB_QUIET_NOTE}</i>")
    assert "\n" not in copy.STATUS_HUB_QUIET_NOTE


def test_keyboard_shape_quiet_off(store, tmp_path):
    scr = _run(status_hub.build_status_screen(_bot_data(store, tmp_path)))
    assert _labels(scr.rows) == [[copy.REFRESH], ["🔇 Mode Senyap: Mati"], [copy.BACK]]
    assert _callbacks(scr.rows) == [["nv:sx"], ["nv:sx:q"], ["nv:h"]]
    quiet = scr.rows[1][0]
    assert getattr(quiet, "style", None) is None
    assert_keyboard_ok(kit.markup(scr.rows))


def test_keyboard_shape_quiet_on_is_success(store, tmp_path):
    set_quiet(store, True)
    scr = _run(status_hub.build_status_screen(_bot_data(store, tmp_path)))
    quiet = scr.rows[1][0]
    assert quiet.text == "🔇 Mode Senyap: Nyala"
    assert quiet.style == kit.SUCCESS
    assert quiet.callback_data == "nv:sx:q"
    assert_keyboard_ok(kit.markup(scr.rows))


def test_no_router_shows_not_configured_without_quote(store, tmp_path):
    scr = _run(status_hub.build_status_screen(_bot_data(store, tmp_path, router=None)))
    assert texts.AI_NOT_CONFIGURED in scr.text
    assert "<blockquote" not in scr.text
    assert texts.STATUS_HINDSIGHT_OK in scr.text  # the status part still renders


def test_router_not_configured_has_no_quote(store, tmp_path):
    router = StatusRouter(RouterStatus(False, (), 0, 0, None, None))
    scr = _run(status_hub.build_status_screen(_bot_data(store, tmp_path, router=router)))
    assert texts.AI_NOT_CONFIGURED in scr.text
    assert "<blockquote" not in scr.text


def test_values_are_html_escaped(store, tmp_path):
    router = _router(models=("vendor/<b>&model",))
    scr = _run(status_hub.build_status_screen(_bot_data(store, tmp_path, router=router)))
    assert "vendor/&lt;b&gt;&amp;model" in scr.text
    assert "<b>&model" not in scr.text


def test_failing_check_shows_unreadable_and_others_remain(store, tmp_path, monkeypatch):
    async def boom(reader):
        raise RuntimeError("down")

    monkeypatch.setattr(monitor_status, "check_hindsight_health", boom)
    scr = _run(status_hub.build_status_screen(_bot_data(store, tmp_path)))
    assert texts.STATUS_HINDSIGHT_UNREADABLE in scr.text
    assert texts.STATUS_DRIVE_OK in scr.text
    assert "Key sehat: 2/3" in scr.text


def test_failing_router_status_is_soft(store, tmp_path):
    class Broken:
        def status(self):
            raise RuntimeError("x")

    scr = _run(status_hub.build_status_screen(_bot_data(store, tmp_path, router=Broken())))
    assert texts.STATUS_OPENROUTER_UNREADABLE in scr.text
    assert texts.STATUS_HINDSIGHT_OK in scr.text


# --- refresh and toggle through nv_callback --------------------------------------------
def test_refresh_edits_in_place_and_keeps_setting(store, tmp_path):
    ctx = _context(_bot_data(store, tmp_path))
    query, message = _tap("nv:sx", ctx)
    assert query.answers == [(None, {})]
    assert len(message.edits) == 1 and message.replies == []
    assert message.edits[0]["text"].startswith(f"<b>{copy.STATUS_HUB_TITLE}</b>")
    assert is_quiet(store) is False


def test_toggle_flips_and_persists_setting(store, tmp_path):
    ctx = _context(_bot_data(store, tmp_path))
    query, message = _tap("nv:sx:q", ctx)
    assert is_quiet(store) is True
    assert store.get_setting("ui_quiet_mode") == "1"
    assert len(query.answers) == 1
    markup = message.edits[0]["reply_markup"]
    toggle = markup.inline_keyboard[1][0]
    assert toggle.text == "🔇 Mode Senyap: Nyala" and toggle.style == kit.SUCCESS

    _, message2 = _tap("nv:sx:q", ctx)
    assert is_quiet(store) is False
    toggle2 = message2.edits[0]["reply_markup"].inline_keyboard[1][0]
    assert toggle2.text == "🔇 Mode Senyap: Mati"


def test_quiet_mode_survives_a_new_screen_build(store, tmp_path):
    ctx = _context(_bot_data(store, tmp_path))
    _tap("nv:sx:q", ctx)
    scr = _run(status_hub.build_status_screen(ctx.bot_data))
    assert scr.rows[1][0].text == "🔇 Mode Senyap: Nyala"


# --- commands open the same screen -------------------------------------------------------
def _command_update():
    message = FakeMessage("/status")
    return message, SimpleNamespace(effective_message=message)


def test_status_command_sends_the_screen(store, tmp_path):
    message, update = _command_update()
    data = _bot_data(store, tmp_path)
    _run(monitor_status.status_command(update, _context(data)))
    assert len(message.replies) == 1
    reply = message.replies[0]
    assert reply.text.startswith(f"<b>{copy.STATUS_HUB_TITLE}</b>")
    assert texts.STATUS_HINDSIGHT_OK in reply.text
    assert reply.parse_mode == "HTML"
    assert _callbacks([[b for row in reply.reply_markup.inline_keyboard for b in row]]) == [
        ["nv:sx", "nv:sx:q", "nv:h"]
    ]
    assert "Key sehat: 2/3" in reply.text


def test_model_command_sends_the_same_screen(store, tmp_path):
    message, update = _command_update()
    _run(ai_commands.model_command(update, _context(_bot_data(store, tmp_path))))
    assert len(message.replies) == 1
    reply = message.replies[0]
    assert reply.text.startswith(f"<b>{copy.STATUS_HUB_TITLE}</b>")
    assert "1. model-a" in reply.text and texts.STATUS_HINDSIGHT_OK in reply.text


def test_model_command_without_router_keeps_plain_reply(store, tmp_path):
    message, update = _command_update()
    _run(ai_commands.model_command(update, _context(_bot_data(store, tmp_path, router=None))))
    assert [r.text for r in message.replies] == [texts.AI_NOT_CONFIGURED]
    assert not hasattr(message.replies[0], "reply_markup")


def test_status_command_without_router_still_replies(store, tmp_path):
    message, update = _command_update()
    _run(monitor_status.status_command(update, _context(_bot_data(store, tmp_path, router=None))))
    assert len(message.replies) == 1
    assert texts.AI_NOT_CONFIGURED in message.replies[0].text


def test_commands_ignore_updates_without_message(store, tmp_path):
    ctx = _context(_bot_data(store, tmp_path))
    update = SimpleNamespace(effective_message=None)
    _run(monitor_status.status_command(update, ctx))
    _run(ai_commands.model_command(update, ctx))


def test_screen_is_registered_on_import():
    import importlib

    saved = dict(nav.SCREENS)
    nav.SCREENS.pop("sx", None)
    try:
        importlib.reload(status_hub)
        assert "sx" in nav.SCREENS
    finally:
        nav.SCREENS.clear()
        nav.SCREENS.update(saved)
