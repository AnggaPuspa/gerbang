"""Settings for the Media Perception Worker (all optional)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from app.config import (
    ConfigError,
    _get,
    _get_bool,
    _get_int,
    _http_origin,
    _split_list,
)

KNOWN_PROVIDERS = frozenset({"groq", "openrouter", "mistral"})
DEFAULT_VISION_CHAIN = ("groq", "openrouter")
DEFAULT_DOC_CHAIN = ("groq", "openrouter")
DEFAULT_AUDIO_CHAIN = ("openrouter", "groq")


def _chain(env: Mapping[str, str], name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    names = tuple(dict.fromkeys(p.lower() for p in _split_list(_get(env, name))))
    if not names:
        return default
    if any(n not in KNOWN_PROVIDERS for n in names):
        raise ConfigError(name, "contains an unknown provider name")
    return names


@dataclass(frozen=True)
class MediaSettings:
    enabled: bool = True
    vision_chain: tuple[str, ...] = DEFAULT_VISION_CHAIN
    doc_chain: tuple[str, ...] = DEFAULT_DOC_CHAIN
    audio_chain: tuple[str, ...] = DEFAULT_AUDIO_CHAIN
    groq_vision_model: str = "qwen/qwen3.8-27b"
    groq_audio_model: str = "whisper-large-v3-turbo"
    openrouter_vision_model: str = "nvidia/nemotron-3.5-super-vl:free"
    image_max_bytes: int = 1_572_864
    pdf_max_mb: int = 6
    scan_min_chars: int = 40
    scan_max_pages: int = 2
    paid_ocr: bool = False
    result_max_chars: int = 1500
    timeout_seconds: int = 45
    voice_to_agent: bool = False
    legacy_image_to_agent: bool = False
    mistral_api_key: str = field(default="", repr=False)
    mistral_ocr_model: str = "mistral-ocr-latest"
    mistral_audio_model: str = "voxtral-mini-latest"
    mistral_vision_model: str = "mistral-small-latest"
    mistral_base_url: str = "https://api.mistral.ai/v1"

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "MediaSettings":
        d = cls()
        return cls(
            enabled=_get_bool(env, "MEDIA_WORKER_ENABLED", d.enabled),
            vision_chain=_chain(env, "MEDIA_VISION_CHAIN", d.vision_chain),
            doc_chain=_chain(env, "MEDIA_DOC_CHAIN", d.doc_chain),
            audio_chain=_chain(env, "MEDIA_AUDIO_CHAIN", d.audio_chain),
            groq_vision_model=_get(env, "MEDIA_GROQ_VISION_MODEL", d.groq_vision_model),
            groq_audio_model=_get(env, "MEDIA_GROQ_AUDIO_MODEL", d.groq_audio_model),
            openrouter_vision_model=_get(
                env, "MEDIA_OPENROUTER_VISION_MODEL", d.openrouter_vision_model
            ),
            image_max_bytes=_get_int(
                env, "MEDIA_IMAGE_MAX_BYTES", d.image_max_bytes,
                minimum=10_000, maximum=20_971_520,
            ),
            pdf_max_mb=_get_int(env, "MEDIA_PDF_MAX_MB", d.pdf_max_mb, minimum=1, maximum=20),
            scan_min_chars=_get_int(
                env, "MEDIA_SCAN_MIN_CHARS", d.scan_min_chars, minimum=0, maximum=2000
            ),
            scan_max_pages=_get_int(
                env, "MEDIA_SCAN_MAX_PAGES", d.scan_max_pages, minimum=1, maximum=5
            ),
            paid_ocr=_get_bool(env, "MEDIA_PAID_OCR", d.paid_ocr),
            result_max_chars=_get_int(
                env, "MEDIA_RESULT_MAX_CHARS", d.result_max_chars, minimum=200, maximum=6000
            ),
            timeout_seconds=_get_int(
                env, "MEDIA_TIMEOUT_SECONDS", d.timeout_seconds, minimum=5, maximum=180
            ),
            voice_to_agent=_get_bool(env, "MEDIA_VOICE_TO_AGENT", d.voice_to_agent),
            legacy_image_to_agent=_get_bool(
                env, "MEDIA_LEGACY_IMAGE_TO_AGENT", d.legacy_image_to_agent
            ),
            mistral_api_key=_get(env, "MISTRAL_API_KEY"),
            mistral_ocr_model=_get(env, "MISTRAL_OCR_MODEL", d.mistral_ocr_model),
            mistral_audio_model=_get(env, "MISTRAL_AUDIO_MODEL", d.mistral_audio_model),
            mistral_vision_model=_get(env, "MISTRAL_VISION_MODEL", d.mistral_vision_model),
            mistral_base_url=_http_origin(
                "MISTRAL_BASE_URL", _get(env, "MISTRAL_BASE_URL", d.mistral_base_url)
            ),
        )
