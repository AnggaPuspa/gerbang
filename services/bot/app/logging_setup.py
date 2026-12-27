"""Stdout logging with secret redaction."""

from __future__ import annotations

import logging
import re
import sys
import traceback
from typing import Iterable

from app.config import REDACTED, Settings

_NOISY_LOGGERS = ("httpx", "httpcore")
_PREVIEW_URL = re.compile(r"/p/[A-Za-z0-9_\-.~%]{8,}")
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def collect_secrets(settings: Settings) -> tuple[str, ...]:
    """All non-empty secret values from settings, longest first."""
    values = [
        settings.telegram_bot_token,
        *settings.openrouter_api_keys,
        settings.hindsight_api_tenant_api_key,
        settings.github_token,
        settings.lms.token,
        settings.media.mistral_api_key,
        settings.nvidia_api_key,
        settings.gemini_api_key,
        settings.groq_api_key,
        settings.llm_api_key,
        settings.deepseek_api_key,
        settings.mcp_auth_token,
        settings.drive_mcp_token,
    ]
    return tuple(sorted({v for v in values if v}, key=len, reverse=True))


class RedactionFilter(logging.Filter):
    """Replace known secret values in log messages and tracebacks with [REDACTED]."""

    def __init__(self, secrets: Iterable[str]) -> None:
        super().__init__()
        self._secrets = tuple(sorted({s for s in secrets if s}, key=len, reverse=True))

    def redact(self, text: str) -> str:
        if "/p/" in text:
            text = _PREVIEW_URL.sub("/p/[REDACTED]", text)
        for secret in self._secrets:
            if secret in text:
                text = text.replace(secret, REDACTED)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # malformed format args; fall back to raw msg
            message = str(record.msg)
        record.msg = self.redact(message)
        record.args = None
        if record.exc_info:
            record.exc_text = self.redact(
                "".join(traceback.format_exception(*record.exc_info)).rstrip("\n")
            )
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = self.redact(record.exc_text)
        if record.stack_info:
            record.stack_info = self.redact(record.stack_info)
        return True


def setup_logging(settings: Settings, stream=None) -> None:
    """Configure root logger: stdout handler at LOG_LEVEL with redaction."""
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    # Filter on the handler so records from every logger are redacted.
    handler.addFilter(RedactionFilter(collect_secrets(settings)))

    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(settings.log_level)

    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
