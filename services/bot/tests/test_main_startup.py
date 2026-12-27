"""main() must not leak the bot token when startup fails."""

from __future__ import annotations

import io
import logging

import pytest
from telegram.error import InvalidToken

from app import main as main_mod
from app.config import REDACTED, Settings

TOKEN = "123456:ABC-telegram-secret-token"


@pytest.mark.parametrize(
    "exc", [InvalidToken(f"bad token {TOKEN}"), RuntimeError(f"boom {TOKEN}")]
)
def test_startup_failure_exits_without_leaking_token(monkeypatch, exc):
    settings = Settings.from_env(
        {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_ALLOWED_USER_ID": "42"}
    )
    stream = io.StringIO()
    monkeypatch.setattr(main_mod, "load_settings", lambda: settings)
    monkeypatch.setattr(
        main_mod,
        "setup_logging",
        lambda s: __import__("app.logging_setup", fromlist=["x"]).setup_logging(s, stream),
    )

    def boom(_settings):
        raise exc

    monkeypatch.setattr(main_mod, "build_application", boom)
    try:
        with pytest.raises(SystemExit) as ei:
            main_mod.main()
    finally:
        logging.getLogger().handlers.clear()
    assert ei.value.code not in (0, None)
    assert TOKEN not in str(ei.value.code)
    out = stream.getvalue()
    assert TOKEN not in out
    assert REDACTED in out or "rejected" in out
