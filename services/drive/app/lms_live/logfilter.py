"""Logging filter that removes the LMS token and token-like query patterns from log records."""
from __future__ import annotations

import logging
import re

REDACTED = "[redacted]"
_PATTERN = re.compile(r"(?i)\b(wstoken|token)=[^&\s\"']+")
_LOGGERS = ("", "httpx", "httpcore", "app")


def redact(text: str, token: str = "") -> str:
    text = _PATTERN.sub(lambda m: f"{m.group(1)}={REDACTED}", text)
    return text.replace(token, REDACTED) if token else text


class TokenRedactingFilter(logging.Filter):
    def __init__(self, token: str = "") -> None:
        super().__init__()
        self._token = token

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad format string must not break logging
            message = str(record.msg)
        record.msg, record.args = redact(message, self._token), ()
        if record.exc_info:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info), self._token)
        return True


def install_log_filter(token: str) -> TokenRedactingFilter:
    """Attach one filter to the root handlers and the HTTP loggers (safe to call twice)."""
    flt = TokenRedactingFilter(token)
    for name in _LOGGERS:
        target = logging.getLogger(name)
        for old in [f for f in target.filters if isinstance(f, TokenRedactingFilter)]:
            target.removeFilter(old)
        target.addFilter(flt)
    for handler in logging.getLogger().handlers:
        for old in [f for f in handler.filters if isinstance(f, TokenRedactingFilter)]:
            handler.removeFilter(old)
        handler.addFilter(flt)
    return flt
