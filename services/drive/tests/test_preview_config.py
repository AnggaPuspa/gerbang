"""Preview settings parsing and validation."""

from __future__ import annotations

import pytest

from app.config import ConfigError, Settings

BASE = {"DRIVE_MCP_TOKEN": "t" * 30}


def load(**extra: str) -> Settings:
    return Settings.from_env({**BASE, **extra})


def test_defaults() -> None:
    s = load()
    assert s.public_base_url == "https://drive-mcp.example.com"
    assert s.preview_enabled is True
    assert s.preview_ttl_minutes == 30
    assert s.preview_signing_key == ""
    assert s.preview_max_bytes == 100 * 1024 * 1024
    assert s.preview_text_max_bytes == 5 * 1024 * 1024


def test_custom_values_and_trailing_slash() -> None:
    s = load(
        PUBLIC_BASE_URL="https://files.example.com/", PREVIEW_ENABLED="false",
        PREVIEW_TTL_MINUTES="1440", PREVIEW_MAX_MB="2.5", PREVIEW_SIGNING_KEY="s" * 24,
    )
    assert s.public_base_url == "https://files.example.com"
    assert not s.preview_enabled and s.preview_ttl_minutes == 1440
    assert s.preview_max_bytes == int(2.5 * 1024 * 1024)
    assert "s" * 24 not in repr(s)


@pytest.mark.parametrize("url", ["http://localhost:8000", "http://127.0.0.1:8000/"])
def test_http_allowed_only_for_localhost(url: str) -> None:
    assert load(PUBLIC_BASE_URL=url).public_base_url == url.rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "http://drive.example.com", "ftp://x.com", "https://", "drive.example.com",
        "https://user:secret@example.com", "https://x.com/sub", "https://x.com?a=1", "https://x.com#f",
        "https://x.com:abc",
    ],
)
def test_bad_public_base_url(url: str) -> None:
    with pytest.raises(ConfigError) as err:
        load(PUBLIC_BASE_URL=url)
    assert "PUBLIC_BASE_URL" in str(err.value)
    assert "secret" not in str(err.value)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PREVIEW_TTL_MINUTES", "0"), ("PREVIEW_TTL_MINUTES", "1441"), ("PREVIEW_TTL_MINUTES", "x"),
        ("PREVIEW_MAX_MB", "0"), ("PREVIEW_MAX_MB", "abc"), ("PREVIEW_ENABLED", "maybe"),
    ],
)
def test_bad_numbers_name_the_variable(name: str, value: str) -> None:
    with pytest.raises(ConfigError, match=name):
        load(**{name: value})


def test_short_signing_key_never_echoed() -> None:
    with pytest.raises(ConfigError) as err:
        load(PREVIEW_SIGNING_KEY="tooshort")
    assert "PREVIEW_SIGNING_KEY" in str(err.value) and "tooshort" not in str(err.value)
