"""MediaSettings: defaults, bounds, chains, secret handling."""
from __future__ import annotations

import logging

import pytest

from app.config import ConfigError, Settings
from app.logging_setup import RedactionFilter, collect_secrets
from app.media.config import MediaSettings

BASE = {"TELEGRAM_BOT_TOKEN": "tg-token-xyz", "TELEGRAM_ALLOWED_USER_ID": "42"}


def env(**extra: str) -> dict[str, str]:
    return {**BASE, **extra}


def test_defaults():
    m = Settings.from_env(env()).media
    assert m.enabled is True
    assert m.vision_chain == ("groq", "openrouter")
    assert m.doc_chain == ("groq", "openrouter")
    assert m.audio_chain == ("openrouter", "groq")
    assert m.groq_vision_model == "qwen/qwen3.8-27b"
    assert m.groq_audio_model == "whisper-large-v3-turbo"
    assert m.openrouter_vision_model == "nvidia/nemotron-3.5-super-vl:free"
    assert (m.image_max_bytes, m.pdf_max_mb, m.scan_min_chars) == (1_572_864, 6, 40)
    assert (m.scan_max_pages, m.result_max_chars, m.timeout_seconds) == (2, 1500, 45)
    assert (m.paid_ocr, m.voice_to_agent, m.legacy_image_to_agent) == (False, False, False)
    assert m.mistral_api_key == ""
    assert m.mistral_ocr_model == "mistral-ocr-latest"
    assert m.mistral_audio_model == "voxtral-mini-latest"
    assert m.mistral_vision_model == "mistral-small-latest"
    assert m.mistral_base_url == "https://api.mistral.ai/v1"


def test_settings_default_media_field():
    assert MediaSettings().enabled is True
    assert Settings(telegram_bot_token="t", allowed_user_id=1).media.enabled is True


def test_chain_parsing_dedupes_and_lowercases():
    m = Settings.from_env(env(MEDIA_VISION_CHAIN="Mistral, groq,mistral")).media
    assert m.vision_chain == ("mistral", "groq")


def test_empty_chain_uses_default():
    assert Settings.from_env(env(MEDIA_AUDIO_CHAIN="  ")).media.audio_chain == ("openrouter", "groq")


@pytest.mark.parametrize("var", ["MEDIA_VISION_CHAIN", "MEDIA_DOC_CHAIN", "MEDIA_AUDIO_CHAIN"])
def test_unknown_chain_name_names_only_variable(var):
    with pytest.raises(ConfigError) as e:
        Settings.from_env(env(**{var: "groq,gemini"}))
    assert e.value.variable == var
    assert "gemini" not in str(e.value)


@pytest.mark.parametrize(
    "var,low,high",
    [
        ("MEDIA_IMAGE_MAX_BYTES", "9999", "20971521"),
        ("MEDIA_PDF_MAX_MB", "0", "21"),
        ("MEDIA_SCAN_MIN_CHARS", "-1", "2001"),
        ("MEDIA_SCAN_MAX_PAGES", "0", "6"),
        ("MEDIA_RESULT_MAX_CHARS", "199", "6001"),
        ("MEDIA_TIMEOUT_SECONDS", "4", "181"),
    ],
)
def test_bounds(var, low, high):
    for bad in (low, high, "abc"):
        with pytest.raises(ConfigError) as e:
            Settings.from_env(env(**{var: bad}))
        assert e.value.variable == var


def test_bool_parsing():
    assert Settings.from_env(env(MEDIA_WORKER_ENABLED="false")).media.enabled is False
    assert Settings.from_env(env(MEDIA_PAID_OCR="yes")).media.paid_ocr is True
    with pytest.raises(ConfigError):
        Settings.from_env(env(MEDIA_VOICE_TO_AGENT="maybe"))


def test_bad_mistral_base_url():
    with pytest.raises(ConfigError) as e:
        Settings.from_env(env(MISTRAL_BASE_URL="ftp://x"))
    assert e.value.variable == "MISTRAL_BASE_URL"


def test_mistral_key_not_in_repr_and_redacted(caplog):
    s = Settings.from_env(env(MISTRAL_API_KEY="mistral-secret-000"))
    assert "mistral-secret-000" not in repr(s)
    assert "mistral-secret-000" not in repr(s.media)
    assert "mistral-secret-000" in collect_secrets(s)
    f = RedactionFilter(collect_secrets(s))
    assert "mistral-secret-000" not in f.redact("key=mistral-secret-000")
