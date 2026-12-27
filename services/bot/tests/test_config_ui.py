"""Settings tests for the Telegram UI overhaul (ASK_STREAMING_ENABLED)."""
from __future__ import annotations

import pytest

from app.config import ConfigError, Settings

BASE_ENV = {"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_ALLOWED_USER_ID": "42"}


def test_streaming_defaults_to_true_when_unset():
    assert Settings.from_env(dict(BASE_ENV)).ask_streaming_enabled is True


def test_streaming_defaults_to_true_when_empty():
    env = {**BASE_ENV, "ASK_STREAMING_ENABLED": "  "}
    assert Settings.from_env(env).ask_streaming_enabled is True


@pytest.mark.parametrize("raw", ["true", "TRUE", "1", "yes", "on"])
def test_streaming_true_values(raw):
    env = {**BASE_ENV, "ASK_STREAMING_ENABLED": raw}
    assert Settings.from_env(env).ask_streaming_enabled is True


@pytest.mark.parametrize("raw", ["false", "FALSE", "0", "no", "off"])
def test_streaming_false_values(raw):
    env = {**BASE_ENV, "ASK_STREAMING_ENABLED": raw}
    assert Settings.from_env(env).ask_streaming_enabled is False


@pytest.mark.parametrize("raw", ["maybe", "zz-secret-value", "2"])
def test_streaming_invalid_value_names_variable_not_value(raw):
    env = {**BASE_ENV, "ASK_STREAMING_ENABLED": raw}
    with pytest.raises(ConfigError) as info:
        Settings.from_env(env)
    assert info.value.variable == "ASK_STREAMING_ENABLED"
    assert "ASK_STREAMING_ENABLED" in str(info.value)
    assert raw not in str(info.value)
