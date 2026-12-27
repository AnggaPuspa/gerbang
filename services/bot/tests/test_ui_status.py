"""Property and extra tests for app/ui/status_hub.py (Status and Model screen).

Example tests live in tests/test_ui_status_examples.py; this file only adds new coverage.
Validates: Requirements 8.2, 8.4, 12.1, 13.2
"""
from __future__ import annotations

import asyncio
import os
import tempfile
from html.parser import HTMLParser
from types import SimpleNamespace

import pytest
from hypothesis import given, strategies as st

from app import texts
from app.monitor import status as monitor_status
from app.monitor.health import CheckResult
from app.store import Store
from app.ui import kit, nav, status_hub
from app.ui.prompts import is_quiet
from tests.conftest import FakeMessage, FakeQuery, assert_keyboard_ok

_ALPHABET = st.sampled_from(list("abcXYZ019 .,:-_/\n<>&"))
_TEXT = st.text(_ALPHABET, min_size=0, max_size=1200)
_VOID_FREE_TAGS = {"b", "i", "blockquote"}


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.balanced = True
        self.data: list[str] = []
        self.tags: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack.pop() != tag:
            self.balanced = False

    def handle_data(self, data):
        self.data.append(data)


def _parse(text: str) -> _Collector:
    parser = _Collector()
    parser.feed(text)
    parser.close()
    return parser


def _run(coro):
    return asyncio.run(coro)


# Feature: telegram-ui-overhaul, Property 2: Keyboards obey the layout rules
# **Validates: Requirements 8.2, 13.2**
@given(status_text=_TEXT, model_text=_TEXT, configured=st.booleans(), quiet=st.booleans())
def test_property_status_screen_keyboard_and_text(status_text, model_text, configured, quiet):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "p.db")
        store = Store(path)
        try:
            store.set_setting("ui_quiet_mode", "1" if quiet else "0")
            assert is_quiet(store) is quiet
            scr = status_hub.status_screen(
                status_text, model_text, model_configured=configured, quiet=is_quiet(store)
            )
        finally:
            store.close()

        # keyboard rules and no primary conflicts
        markup = kit.markup(scr.rows)
        assert_keyboard_ok(markup)
        buttons = [b for row in markup.inline_keyboard for b in row]
        assert sum(1 for b in buttons if getattr(b, "style", None) == kit.PRIMARY) <= 1
        toggle = scr.rows[1][0]
        assert toggle.callback_data == "nv:sx:q"
        assert (toggle.style == kit.SUCCESS) is quiet

        # text is valid HTML
        assert scr.parse_mode == "HTML"
        assert len(scr.text) <= 4096
        parsed = _parse(scr.text)
        assert parsed.balanced and not parsed.stack
        assert set(parsed.tags) <= _VOID_FREE_TAGS
        assert ("blockquote" in parsed.tags) is configured
        # special characters were escaped: the parsed text carries the input verbatim
        body = "".join(parsed.data)
        assert status_text in body and model_text in body

        # the toggle state persists in bot_setting across a reopened Store
        again = Store(path)
        try:
            assert again.get_setting("ui_quiet_mode") == ("1" if quiet else "0")
            assert is_quiet(again) is quiet
        finally:
            again.close()


# --- toggle and failing checks through the callback path -------------------------------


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
    async def hindsight_ok(reader):
        return CheckResult("hindsight_health", True)

    async def http_ok(name, url, **kw):
        return CheckResult(f"{name}_health", True)

    monkeypatch.setattr(monitor_status, "check_hindsight_health", hindsight_ok)
    monkeypatch.setattr(monitor_status, "check_http_health", http_ok)


def _ctx(store, tmp_path):
    data = {
        "store": store,
        "settings": SimpleNamespace(
            bridge_db_path=str(tmp_path / "missing.db"),
            ingest_stuck_minutes=30,
            drive_mcp_health_url="http://drive.invalid/health",
        ),
        "hindsight": object(),
    }
    return SimpleNamespace(application=SimpleNamespace(bot_data=data), bot_data=data, bot=None)


def _tap(data_str, ctx):
    message = FakeMessage(message_id=1)
    query = FakeQuery(data_str, message)
    update = SimpleNamespace(callback_query=query, effective_message=message)
    _run(nav.nv_callback(update, ctx))
    return query, message


def test_quiet_toggle_flips_exactly_once_per_tap(store, tmp_path, monkeypatch):
    calls: list[bool] = []
    real = status_hub.set_quiet

    def spy(s, value):
        calls.append(value)
        real(s, value)

    monkeypatch.setattr(status_hub, "set_quiet", spy)
    ctx = _ctx(store, tmp_path)
    expected = False
    for _ in range(5):
        expected = not expected
        _, message = _tap("nv:sx:q", ctx)
        assert is_quiet(store) is expected
        assert len(message.edits) == 1
    assert calls == [True, False, True, False, True]
    # a refresh tap never changes the setting
    _tap("nv:sx", ctx)
    assert calls == [True, False, True, False, True] and is_quiet(store) is True


def test_failing_drive_check_is_unreadable_and_does_not_raise(store, tmp_path, monkeypatch):
    async def boom(name, url, **kw):
        raise RuntimeError("down")

    monkeypatch.setattr(monitor_status, "check_http_health", boom)
    ctx = _ctx(store, tmp_path)
    query, message = _tap("nv:sx", ctx)
    assert len(message.edits) == 1
    text = message.edits[0]["text"]
    assert texts.STATUS_DRIVE_UNREADABLE in text
    assert texts.STATUS_HINDSIGHT_OK in text
