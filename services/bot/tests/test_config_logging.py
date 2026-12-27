"""Unit tests for app.config validation and app.logging_setup redaction."""

from __future__ import annotations

import io
import logging

import pytest

from app.config import REDACTED, ConfigError, Settings, load_settings
from app.logging_setup import RedactionFilter, setup_logging

TOKEN = "123456:ABC-telegram-secret-token"
OR_KEYS = "sk-or-key-one-aaaa,sk-or-key-two-bbbb"
HS_KEY = "hindsight-secret-cccc"
GH_TOKEN = "ghp_githubsecretdddd"


def base_env(**over: str) -> dict[str, str]:
    env = {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_ALLOWED_USER_ID": "42"}
    env.update(over)
    return env


# --- required / invalid values -------------------------------------------------


def test_valid_minimal_env():
    s = Settings.from_env(base_env())
    assert s.allowed_user_id == 42
    assert s.hindsight_read_banks == ()
    assert s.hindsight_auto_banks is True


def test_missing_user_id():
    with pytest.raises(ConfigError) as ei:
        Settings.from_env({"TELEGRAM_BOT_TOKEN": TOKEN})
    assert ei.value.variable == "TELEGRAM_ALLOWED_USER_ID"


def test_missing_token():
    with pytest.raises(ConfigError) as ei:
        Settings.from_env({"TELEGRAM_ALLOWED_USER_ID": "42"})
    assert ei.value.variable == "TELEGRAM_BOT_TOKEN"


@pytest.mark.parametrize("bad", ["abc", "0", "-5", "12.5", "   "])
def test_invalid_user_id(bad):
    with pytest.raises(ConfigError) as ei:
        Settings.from_env(base_env(TELEGRAM_ALLOWED_USER_ID=bad))
    assert ei.value.variable == "TELEGRAM_ALLOWED_USER_ID"


def test_load_settings_exits_nonzero_without_leaking_value(caplog):
    with caplog.at_level(logging.ERROR):
        with pytest.raises(SystemExit) as ei:
            load_settings(base_env(TELEGRAM_ALLOWED_USER_ID="not-a-number-xyz"))
    assert ei.value.code != 0
    assert "TELEGRAM_ALLOWED_USER_ID" in caplog.text
    assert "not-a-number-xyz" not in caplog.text


# --- list parsing and personal removal -----------------------------------------


def test_list_parsing_trims_and_drops_empty():
    s = Settings.from_env(
        base_env(
            OPENROUTER_API_KEYS=" k1 , ,k2,",
            OPENROUTER_MODELS="m1,m2",
            GITHUB_REPOS="a/b, c/d",
        )
    )
    assert s.openrouter_api_keys == ("k1", "k2")
    assert s.openrouter_models == ("m1", "m2")
    assert s.github_repos == ("a/b", "c/d")


def test_invalid_repo_rejected():
    with pytest.raises(ConfigError) as ei:
        Settings.from_env(base_env(GITHUB_REPOS="not-a-repo"))
    assert ei.value.variable == "GITHUB_REPOS"


def test_explicit_read_banks_keep_personal():
    s = Settings.from_env(base_env(HINDSIGHT_READ_BANKS="notes, personal ,courses"))
    assert s.hindsight_auto_banks is False
    assert s.hindsight_read_banks == ("notes", "personal", "courses")


def test_auto_read_banks():
    s = Settings.from_env(base_env(HINDSIGHT_READ_BANKS="auto"))
    assert s.hindsight_auto_banks is True
    assert s.hindsight_read_banks == ()


def test_only_personal_is_kept():
    s = Settings.from_env(base_env(HINDSIGHT_READ_BANKS="personal"))
    assert s.hindsight_auto_banks is False
    assert s.hindsight_read_banks == ("personal",)


# --- redaction -----------------------------------------------------------------


def full_env() -> dict[str, str]:
    return base_env(
        OPENROUTER_API_KEYS=OR_KEYS,
        HINDSIGHT_API_TENANT_API_KEY=HS_KEY,
        GITHUB_TOKEN=GH_TOKEN,
    )


ALL_SECRETS = [TOKEN, "sk-or-key-one-aaaa", "sk-or-key-two-bbbb", HS_KEY, GH_TOKEN]


def test_settings_repr_hides_secrets():
    s = Settings.from_env(full_env())
    for text in (repr(s), str(s)):
        for secret in ALL_SECRETS:
            assert secret not in text
        assert REDACTED in text


def test_logs_do_not_contain_secrets():
    s = Settings.from_env(full_env())
    buf = io.StringIO()
    setup_logging(s, stream=buf)
    log = logging.getLogger("test.redaction")
    try:
        log.info("token=%s keys=%s", TOKEN, OR_KEYS)
        log.warning("hs %s gh %s", HS_KEY, GH_TOKEN)
        try:
            raise RuntimeError(f"failed with {TOKEN} and {GH_TOKEN}")
        except RuntimeError:
            log.exception("boom %s", HS_KEY)
        out = buf.getvalue()
        for secret in ALL_SECRETS:
            assert secret not in out
        assert REDACTED in out
    finally:
        logging.getLogger().handlers.clear()


def test_httpx_loggers_below_info():
    setup_logging(Settings.from_env(full_env()), stream=io.StringIO())
    try:
        for name in ("httpx", "httpcore"):
            assert logging.getLogger(name).level >= logging.WARNING
    finally:
        logging.getLogger().handlers.clear()


def test_redaction_filter_without_secrets_is_noop():
    rec = logging.LogRecord("x", logging.INFO, __file__, 1, "hello %s", ("w",), None)
    assert RedactionFilter([]).filter(rec) is True
    assert rec.getMessage() == "hello w"
